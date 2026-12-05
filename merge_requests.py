import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import NamedTuple

logger = logging.getLogger(__name__)

MERGE_REQUEST_PATH = re.compile(r"^/(?P<project>.+?)/-/merge_requests/(?P<iid>\d+)(?:/[^/]+)?/?$")
NOTE_FRAGMENT = re.compile(r"note_(\d+)")
COMMIT_SHA = re.compile(r"[0-9a-f]{7,64}")
STATUS_COLORS = {
    "Open": "gray",
    "Review requested": "yellow",
    "Changes requested": "red",
    "Approved": "green",
    "Merged": "blue",
    "Closed": "red",
}
PENDING_REVIEW_STATES = {"unreviewed", "review_started", "unapproved"}
BLOCKED_LABEL = "blocked"
MERGE_REQUEST_QUERY = """
query($project: ID!, $iid: String!) {
  project(fullPath: $project) {
    mergeRequest(iid: $iid) {
      id
      iid
      title
      description
      state
      webUrl
      updatedAt
      approved
      approvedBy { nodes { name } }
      labels { nodes { title } }
      diffStatsSummary { additions deletions }
      assignees { nodes { name avatarUrl webUrl } }
      reviewers { nodes { name avatarUrl webUrl mergeRequestInteraction { reviewState } } }
    }
  }
}
"""
TEXT_MAX_LENGTH = 3000
MERGE_REQUEST_DISPLAY_ORDER = ["status", "blocked", "changes", "assignees", "reviewers", "description"]
COMMENT_DISPLAY_ORDER = ["merge_request", "date_created", "description"]
COMMIT_DISPLAY_ORDER = ["changes", "created_by", "date_created", "merge_request", "description"]


class MergeRequestLink(NamedTuple):
    project: str
    iid: str
    note_id: str | None = None
    commit_sha: str | None = None


def parse_merge_request_url(url):
    parts = urllib.parse.urlsplit(url)
    match = MERGE_REQUEST_PATH.match(parts.path)
    if parts.scheme != "https" or parts.netloc != "gitlab.com" or not match:
        return None
    note = NOTE_FRAGMENT.fullmatch(parts.fragment)
    if note:
        return MergeRequestLink(match["project"], match["iid"], note_id=note[1])
    commit_ids = urllib.parse.parse_qs(parts.query).get("commit_id", [])
    if commit_ids and COMMIT_SHA.fullmatch(commit_ids[0]):
        return MergeRequestLink(match["project"], match["iid"], commit_sha=commit_ids[0])
    return MergeRequestLink(match["project"], match["iid"])


def project_path(project):
    return f"projects/{urllib.parse.quote(project, safe='')}"


def gitlab_json(request):
    started = time.monotonic()
    status = headers = None
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status, headers = response.status, response.headers
            return json.load(response)
    except urllib.error.HTTPError as error:
        status, headers = error.code, error.headers
        raise
    finally:
        logger.info(
            "gitlab %s status=%s seconds=%.3f ratelimit_remaining=%s ratelimit_limit=%s",
            urllib.parse.urlsplit(request.full_url).path,
            status,
            time.monotonic() - started,
            headers and headers.get("RateLimit-Remaining"),
            headers and headers.get("RateLimit-Limit"),
        )


def gitlab_get(path, token):
    return gitlab_json(urllib.request.Request(f"https://gitlab.com/api/v4/{path}", headers={"PRIVATE-TOKEN": token}))


def gitlab_graphql(query, variables, token):
    request = urllib.request.Request(
        "https://gitlab.com/api/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    body = gitlab_json(request)
    if body.get("errors"):
        logger.warning("GitLab GraphQL errors: %s", body["errors"])
    return body.get("data") or {}


def user_from_graphql(user):
    avatar_url = urllib.parse.urljoin("https://gitlab.com", user["avatarUrl"]) if user.get("avatarUrl") else None
    return {"name": user["name"], "avatar_url": avatar_url, "web_url": user.get("webUrl")}


def merge_request_from_graphql(node):
    reviewers = node["reviewers"]["nodes"]
    return {
        "id": node["id"].rsplit("/", 1)[-1],
        "iid": node["iid"],
        "title": node["title"],
        "description": node["description"],
        "state": node["state"],
        "web_url": node["webUrl"],
        "updated_at": node["updatedAt"],
        "labels": [label["title"] for label in node["labels"]["nodes"]],
        "diff_stats": node["diffStatsSummary"],
        "assignees": [user_from_graphql(user) for user in node["assignees"]["nodes"]],
        "reviewers": [user_from_graphql(user) for user in reviewers],
        "reviews": [
            {"state": ((user.get("mergeRequestInteraction") or {}).get("reviewState") or "").lower()} for user in reviewers
        ],
        "approvals": {"approved": node["approved"], "approved_by": node["approvedBy"]["nodes"]},
    }


def fetch_merge_request(project, iid, token):
    data = gitlab_graphql(MERGE_REQUEST_QUERY, {"project": project, "iid": iid}, token)
    node = (data.get("project") or {}).get("mergeRequest")
    if node is None:
        logger.warning("GitLab GraphQL returned no merge request for %s!%s (check the token's permissions)", project, iid)
        return None
    return merge_request_from_graphql(node)


def fetch_entity(url, token):
    link = parse_merge_request_url(url)
    if link is None:
        return None
    merge_request_path = f"{project_path(link.project)}/merge_requests/{link.iid}"
    if link.note_id:
        with ThreadPoolExecutor() as pool:
            merge_request = pool.submit(gitlab_get, merge_request_path, token)
            note = pool.submit(gitlab_get, f"{merge_request_path}/notes/{link.note_id}", token)
            return comment_entity(url, merge_request.result(), note.result())
    if link.commit_sha:
        with ThreadPoolExecutor() as pool:
            merge_request = pool.submit(gitlab_get, merge_request_path, token)
            commit = pool.submit(gitlab_get, f"{project_path(link.project)}/repository/commits/{link.commit_sha}", token)
            return commit_entity(url, merge_request.result(), commit.result())
    merge_request = fetch_merge_request(link.project, link.iid, token)
    return merge_request_entity(url, merge_request) if merge_request else None


def truncate(text, max_length):
    return text if len(text) <= max_length else text[: max_length - 1].rstrip() + "…"


def timestamp(iso_datetime):
    return int(datetime.fromisoformat(iso_datetime).timestamp())


def merge_request_status(merge_request):
    if merge_request["state"] == "merged":
        return "Merged"
    if merge_request["state"] != "opened":
        return "Closed"
    review_states = {review["state"] for review in merge_request["reviews"]}
    if "requested_changes" in review_states:
        return "Changes requested"
    if merge_request["approvals"]["approved"] and merge_request["approvals"]["approved_by"]:
        return "Approved"
    if review_states & PENDING_REVIEW_STATES:
        return "Review requested"
    return "Open"


def string_field(key, label, value, **options):
    return {"key": key, "label": label, "type": "string", "value": value, **options}


def markdown_field(text):
    return {"value": truncate(text, TEXT_MAX_LENGTH), "format": "markdown", "long": True}


def user_value(**user):
    return {"type": "slack#/types/user", "user": {key: value for key, value in user.items() if value}}


def gitlab_user_value(user):
    icon = {"url": user["avatar_url"], "alt_text": user["name"]} if user.get("avatar_url") else None
    return user_value(text=user["name"], url=user.get("web_url"), icon=icon)


def users_field(key, label, users):
    return {
        "key": key,
        "label": label if len(users) == 1 else f"{label}s",
        "type": "array",
        "item_type": "slack#/types/user",
        "value": [gitlab_user_value(user) for user in users],
    }


def merge_request_field(merge_request):
    title = f"!{merge_request['iid']} {merge_request['title']}"
    return string_field("merge_request", "Merge request", title, link=merge_request["web_url"], long=True)


def changes_fields(diff_stats):
    if not diff_stats:
        return []
    diff_stat = f"+{diff_stats['additions']:,} −{diff_stats['deletions']:,}"
    return [string_field("changes", "Changes", diff_stat, tag_color="gray")]


def task_entity(url, external_ref, attributes, fields, custom_fields, display_order):
    field_keys = {*fields, *(field["key"] for field in custom_fields)}
    return {
        "app_unfurl_url": url,
        "url": url,
        "external_ref": external_ref,
        "entity_type": "slack#/entities/task",
        "entity_payload": {
            "attributes": attributes | {"product_name": "GitLab"},
            "fields": fields,
            "custom_fields": custom_fields,
            "display_order": [key for key in display_order if key in field_keys],
        },
    }


def merge_request_entity(url, merge_request):
    status = merge_request_status(merge_request)
    assignees = merge_request.get("assignees") or []
    reviewers = merge_request.get("reviewers") or []
    description = (merge_request.get("description") or "").strip()
    blocked = any(name.lower() == BLOCKED_LABEL for name in merge_request.get("labels") or [])

    fields = {"status": {"value": status, "tag_color": STATUS_COLORS[status]}}
    if description:
        fields["description"] = markdown_field(description)
    if assignees:
        assignees_field = users_field("assignees", "Assignee", assignees)
    else:
        assignees_field = string_field("assignees", "Assignee", "Unassigned")
    custom_fields = [assignees_field, *changes_fields(merge_request.get("diff_stats"))]
    if reviewers:
        custom_fields.append(users_field("reviewers", "Reviewer", reviewers))
    if blocked:
        custom_fields.append(string_field("blocked", "Blocked", "Blocked", tag_color="red"))

    attributes = {
        "title": {"text": merge_request["title"]},
        "display_type": "Merge request",
        "display_id": f"!{merge_request['iid']}",
        "metadata_last_modified": timestamp(merge_request["updated_at"]),
    }
    external_ref = {"id": str(merge_request["id"]), "type": "merge_request"}
    return task_entity(url, external_ref, attributes, fields, custom_fields, MERGE_REQUEST_DISPLAY_ORDER)


def comment_entity(url, merge_request, note):
    fields = {"date_created": {"value": timestamp(note["created_at"])}}
    if note["body"].strip():
        fields["description"] = markdown_field(note["body"].strip())
    custom_fields = [merge_request_field(merge_request)]

    attributes = {
        "title": {"text": f"Comment by {note['author']['name']}"},
        "display_type": "Comment",
        "display_id": f"on !{merge_request['iid']}",
        "metadata_last_modified": timestamp(note["updated_at"]),
    }
    external_ref = {"id": str(note["id"]), "type": "merge_request_note"}
    return task_entity(url, external_ref, attributes, fields, custom_fields, COMMENT_DISPLAY_ORDER)


def commit_entity(url, merge_request, commit):
    body = commit["message"].strip().partition("\n")[2].strip()
    fields = {
        "created_by": user_value(text=commit["author_name"], email=commit.get("author_email")),
        "date_created": {"value": timestamp(commit["authored_date"])},
    }
    if body:
        fields["description"] = markdown_field(body)

    attributes = {
        "title": {"text": commit["title"]},
        "display_type": "Commit",
        "display_id": commit["short_id"],
        "metadata_last_modified": timestamp(commit["committed_date"]),
    }
    external_ref = {"id": commit["id"], "type": "commit"}
    custom_fields = [merge_request_field(merge_request), *changes_fields(commit.get("stats"))]
    return task_entity(url, external_ref, attributes, fields, custom_fields, COMMIT_DISPLAY_ORDER)
