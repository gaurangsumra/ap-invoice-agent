"""Start the AP Agent in Slack. Leave this running during the demo (Ctrl+C stops it).

    ~/.ap-agent/venv/bin/python slack_app.py            invoices from Gmail, read by Claude, Sheets and Doc on Google
    ~/.ap-agent/venv/bin/python slack_app.py --local    local files only, no Google (a rehearsal or a fallback)

Uses Socket Mode: nothing is hosted, your Mac connects out to Slack. Keys come from ~/.ap-agent/.env.
"""
import logging
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from slack_bolt import App  # noqa: E402
from slack_bolt.adapter.socket_mode import SocketModeHandler  # noqa: E402

from apagent import secrets  # noqa: E402
from apagent.chat import Chat  # noqa: E402
from apagent.slack_agent import SlackAgent  # noqa: E402
from apagent.store import LocalStore, live_google  # noqa: E402
import run as run_mod  # noqa: E402


log = logging.getLogger("ap-agent")


def build(local=False):
    keys = secrets.load()
    app = App(token=keys["SLACK_BOT_TOKEN"])
    from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler
    app.client.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=3))  # a burst of cards waits, never aborts
    channel = "#" + keys.get("SLACK_CHANNEL", "ap-agent").lstrip("#")
    if local:
        factory, inbox = LocalStore, None
    else:
        live = {}

        def factory():
            if "store" not in live:
                live["store"] = live_google()
            return live["store"]

        def inbox():
            return factory().g.inbox_address()
    hidden = [keys.get(k) for k in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "ANTHROPIC_API_KEY")]
    from apagent.store import RUN_DIR
    agent = SlackAgent(app.client, factory, channel, run_mod.run, inbox_address=inbox, secrets=hidden,
                       state_path=RUN_DIR / ("slack_state_local.pkl" if local else "slack_state.pkl"))
    import anthropic
    doc = "the Settings Doc"
    if not local:
        from apagent import google_io
        try:
            doc = google_io.Google().links()["AP Agent settings"]
        except Exception:  # noqa: BLE001
            pass
    chat = Chat(anthropic.Anthropic(api_key=keys["ANTHROPIC_API_KEY"]), factory, agent.run_for_chat,
                doc_link=doc, secrets=hidden)
    chat.log = agent.log  # an invoice added from chat goes in the audit log
    bot_user = app.client.auth_test()["user_id"]

    from apagent import dashboard
    try:
        dashboard.start(factory)
        log.info("Dashboard: http://localhost:%s", dashboard.PORT)
    except OSError as e:  # the port is taken, often by python3 dashboard.py: Slack keeps working
        log.warning("Dashboard not started (%s). Is python3 dashboard.py already running?", e)

    def in_background(fn, *args):
        threading.Thread(target=fn, args=args, daemon=True).start()

    @app.command("/ap-run")
    def ap_run(ack, command, respond):
        text = command.get("text", "")
        ack(f"Working on: /ap-run {text}".strip())
        log.info("/ap-run %s", text)

        def work():
            try:
                reply = agent.command(text, command.get("user_id"))
            except Exception as e:  # noqa: BLE001 - shown, never crashes the app
                reply = f"Stopped: {agent._safe(e)}"
                log.error("/ap-run failed: %s", agent._safe(e))
            if reply:
                respond(reply)
        in_background(work)

    def tell(respond, msg):
        if msg:
            respond(msg, replace_original=False, response_type="ephemeral")

    def card_choice(kind):
        def handler(ack, body, respond):
            ack()

            def work():
                log.info("card %s %s", kind, body["actions"][0]["value"])
                try:
                    msg = agent.card_click(body["actions"][0]["value"], kind, body["user"]["id"])
                except Exception as e:  # noqa: BLE001
                    msg = f"Stopped: {agent._safe(e)}"
                    log.error("card click failed: %s", agent._safe(e))
                tell(respond, msg)
            in_background(work)
        return handler

    def post_choice(kind):
        def handler(ack, body, respond):
            ack()

            def work():
                log.info("post %s %s", kind, body["actions"][0]["value"])
                try:
                    msg = agent.post_click(body["message"]["ts"], body["actions"][0]["value"], kind,
                                           body["user"]["id"])
                except Exception as e:  # noqa: BLE001
                    msg = f"Stopped: {agent._safe(e)}"
                    log.error("post click failed: %s", agent._safe(e))
                tell(respond, msg)
            in_background(work)
        return handler

    app.action("card_approve")(card_choice("approve"))

    @app.action("card_reject")
    def card_reject(ack, body, respond):
        """Don't send or Not a problem: the reason box opens first."""
        ack()
        tell(respond, agent.open_reason(body["trigger_id"], body["actions"][0]["value"]))

    @app.view("reject_reason")
    def reject_with_reason(ack, body, view):
        ack()
        reason = (view["state"]["values"]["reason"]["text"].get("value") or "").strip()
        key, user = view["private_metadata"], (body.get("user") or {}).get("id")

        def work():
            try:
                msg = agent.card_click(key, "reject", user, reason=reason)
            except Exception as e:  # noqa: BLE001
                msg = f"Stopped: {agent._safe(e)}"
                log.error("card click failed: %s", agent._safe(e))
            if msg:
                log.info("reject not applied: %s", msg)
        in_background(work)
    app.action("post_approve")(post_choice("approve"))
    app.action("post_reject")(post_choice("reject"))

    @app.action("edit_draft")
    def edit(ack, body, respond):
        ack()
        tell(respond, agent.open_editor(body["trigger_id"], body["actions"][0]["value"]))

    @app.view("draft_edit")
    def save(ack, body, view):
        text = view["state"]["values"]["draft"]["text"]["value"] or ""
        key, user = view["private_metadata"], (body.get("user") or {}).get("id")
        problem = agent.draft_problem(key, text)   # no Google call, so Slack's 3 seconds are safe
        if problem:
            ack(response_action="errors", errors={"draft": problem})
            return
        ack()
        in_background(agent.save_draft, key, text, user)

    def answer(channel_id, text, conversation, thread_ts=None):
        """Show 'Working on it', ask the chat, then replace it with the answer."""
        text = text.replace(f"<@{bot_user}>", "").strip() or "hello"
        log.info("chat %s: %s", conversation, text[:120])
        r = app.client.chat_postMessage(channel=channel_id, text="_Working on it…_", thread_ts=thread_ts)
        with agent.lock:  # one Google client is shared with button clicks, and it is not thread safe
            agent.reply_to = (channel_id, thread_ts) if conversation.startswith("thread:") and thread_ts else None
            try:
                reply, blocks = chat.reply(conversation, text)
            finally:
                agent.reply_to = None
        full = None
        if blocks:
            full = [{"type": "section", "text": {"type": "mrkdwn", "text": reply}}] + blocks
        app.client.chat_update(channel=channel_id, ts=r["ts"], text=reply, blocks=full)

    @app.event("app_mention")
    def mention(event):
        thread = event.get("thread_ts") or event["ts"]
        in_background(answer, event["channel"], event.get("text", ""), f"thread:{thread}", thread)

    ap_channel = {}

    def ap_channel_id():
        """The ID of the AP channel, found once by name."""
        if "id" not in ap_channel:
            name = channel.lstrip("#")
            for page in app.client.conversations_list(types="public_channel", limit=200):
                for c in page["channels"]:
                    if c["name"] == name:
                        ap_channel["id"] = c["id"]
        return ap_channel.get("id")

    @app.event("message")
    def message(event):
        if event.get("bot_id") or event.get("subtype"):
            return  # the agent's own messages, edits and joins
        text = event.get("text", "")
        if event.get("channel_type") == "im":
            in_background(answer, event["channel"], text, f"dm:{event['channel']}")
        elif event.get("channel_type") == "channel" and f"<@{bot_user}>" not in text \
                and event["channel"] == ap_channel_id():
            thread = event.get("thread_ts") or event["ts"]  # a mention is answered by app_mention instead
            in_background(answer, event["channel"], text, f"thread:{thread}", thread)

    @app.action("reset_confirm")
    def reset_yes(ack, body):
        ack()

        def work():
            try:
                with agent.lock:
                    msg = chat.confirm_reset(body["actions"][0]["value"])
                    if msg.startswith("Done"):  # a stale button resets nothing, so live cards keep working
                        agent.forget()
                        agent.log("Reset the starting data", body["user"]["id"], details="Confirmed in chat. Every "
                                  "live change and added invoice is undone. Earlier audit rows stay.")
            except Exception as e:  # noqa: BLE001 - shown, never a silent button
                msg = f"Reset stopped: {agent._safe(e)}"
                log.error("reset failed: %s", agent._safe(e))
            app.client.chat_update(channel=body["channel"]["id"], ts=body["message"]["ts"], text=msg, blocks=None)
        in_background(work)

    @app.action("reset_cancel")
    def reset_no(ack, body):
        ack()
        chat.pending_reset.discard(body["actions"][0]["value"])
        app.client.chat_update(channel=body["channel"]["id"], ts=body["message"]["ts"],
                               text="Reset canceled. Nothing changed.", blocks=None)

    return app, keys


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log.setLevel(logging.INFO)
    app, keys = build(local="--local" in argv)
    log.info("AP Agent is connected to Slack. Type /ap-run in Slack.")
    SocketModeHandler(app, keys["SLACK_APP_TOKEN"]).start()


if __name__ == "__main__":
    main()
