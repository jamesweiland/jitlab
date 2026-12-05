import json
import logging
import os
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

from merge_requests import fetch_entity, parse_merge_request_url

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(threadName)s %(name)s %(message)s")

GITLAB_TOKEN = os.environ["GITLAB_TOKEN"]
OWNER_USER_ID = "U0BGETVALMS"
GITLAB_ERRORS = (urllib.error.URLError, TimeoutError)
LISTENER_WORKERS = 10
SLACK_MAX_LINKS_PER_EVENT = 5

app = App(token=os.environ.get("SLACK_BOT_TOKEN"), listener_executor=ThreadPoolExecutor(max_workers=LISTENER_WORKERS))
gitlab_fetchers = ThreadPoolExecutor(max_workers=LISTENER_WORKERS * SLACK_MAX_LINKS_PER_EVENT, thread_name_prefix="gitlab")


def entity_summaries(entities):
    return [
        {
            "title": entity["entity_payload"]["attributes"]["title"]["text"],
            "custom_fields": entity["entity_payload"]["custom_fields"],
        }
        for entity in entities
    ]


def fetch_entity_or_none(url, logger):
    try:
        return fetch_entity(url, GITLAB_TOKEN)
    except GITLAB_ERRORS:
        logger.exception("Could not fetch %s", url)
        return None


@app.middleware
def log_received(body, request, context, logger, next):
    context["received_at"] = time.monotonic()
    lag = time.time() - body["event_time"] if "event_time" in body else None
    logger.info(
        "received type=%s event_id=%s lag_seconds=%s retry=%s event=%s",
        body.get("type"),
        body.get("event_id"),
        lag and round(lag, 1),
        request.headers,
        json.dumps(body.get("event", body)),
    )
    next()


@app.event("link_shared")
def unfurl_merge_requests(event, client, context, logger):
    started = time.monotonic()
    queued = started - context["received_at"]
    supported = sum(parse_merge_request_url(link["url"]) is not None for link in event["links"])
    if event.get("user") != OWNER_USER_ID and not event.get("is_unfurl_refresh"):
        logger.info("link_shared skipped links=%d supported=%d queued_seconds=%.3f", len(event["links"]), supported, queued)
        return

    fetched_entities = gitlab_fetchers.map(lambda link: fetch_entity_or_none(link["url"], logger), event["links"])
    entities = [entity for entity in fetched_entities if entity is not None]

    fetched = time.monotonic()
    if entities:
        response = client.chat_unfurl(unfurl_id=event["unfurl_id"], source=event["source"], metadata={"entities": entities})
        logger.info("chat.unfurl entities=%s response=%s", entity_summaries(entities), response.data)
    logger.info(
        "link_shared done links=%d supported=%d entities=%d queued_seconds=%.3f gitlab_seconds=%.3f slack_seconds=%.3f",
        len(event["links"]),
        supported,
        len(entities),
        queued,
        fetched - started,
        time.monotonic() - fetched,
    )


@app.event("entity_details_requested")
def present_merge_request_details(event, client, context, logger):
    started = time.monotonic()
    queued = started - context["received_at"]
    try:
        present_details(event, client, logger)
    finally:
        logger.info("entity_details_requested done queued_seconds=%.3f seconds=%.3f", queued, time.monotonic() - started)


def present_details(event, client, logger):
    url = event.get("app_unfurl_url") or event["entity_url"]
    trigger_id = event["trigger_id"]
    entity = fetch_entity_or_none(url, logger)
    if entity is None:
        client.api_call("entity.presentDetails", json={"trigger_id": trigger_id, "error": {"status": "internal_error"}})
        return

    del entity["app_unfurl_url"]
    client.api_call("entity.presentDetails", json={"trigger_id": trigger_id, "metadata": json.dumps(entity)})


if __name__ == "__main__":
    SocketModeHandler(app, os.environ.get("SLACK_APP_TOKEN")).start()
