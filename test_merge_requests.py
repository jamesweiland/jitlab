import unittest

from merge_requests import (
    MergeRequestLink,
    comment_entity,
    commit_entity,
    merge_request_entity,
    merge_request_from_graphql,
    merge_request_status,
    parse_merge_request_url,
)

BASE = "https://gitlab.com/group/sub/project/-/merge_requests/123"
SHA = "5c6bb83e0dccb1e1e791cd94260a23627ec30e42"


def merge_request(**overrides):
    return {
        "id": 98765,
        "iid": 123,
        "title": "Fix the <thing>",
        "description": "Line one\n\nline   two & more",
        "state": "opened",
        "updated_at": "2026-01-02T03:04:05.000Z",
        "web_url": BASE,
        "assignees": [gitlab_user("Ada")],
        "reviewers": [],
        "labels": [],
        "reviews": [],
        "approvals": {"approved": False, "approved_by": []},
        "diff_stats": {"additions": 1234, "deletions": 56},
    } | overrides


def note(**overrides):
    return {
        "id": 4367497801,
        "body": "Should this be `None`?",
        "author": {"name": "Grace"},
        "created_at": "2026-01-02T03:04:05.000Z",
        "updated_at": "2026-01-02T03:04:05.000Z",
    } | overrides


def commit(**overrides):
    return {
        "id": SHA,
        "short_id": SHA[:8],
        "title": "Add the thing",
        "message": "Add the thing\n\nBecause we needed it.\n",
        "author_name": "Ada",
        "authored_date": "2026-01-02T03:04:05.000+00:00",
        "committed_date": "2026-01-02T03:04:05.000+00:00",
        "stats": {"additions": 12, "deletions": 3, "total": 15},
    } | overrides


def gitlab_user(name):
    return {
        "id": name.lower(),
        "name": name,
        "avatar_url": f"https://gitlab.com/uploads/{name}.png",
        "web_url": f"https://gitlab.com/{name.lower()}",
    }


def user_chip(name):
    user = {
        "text": name,
        "url": f"https://gitlab.com/{name.lower()}",
        "icon": {"url": f"https://gitlab.com/uploads/{name}.png", "alt_text": name},
    }
    return {"type": "slack#/types/user", "user": user}


def review(name, state):
    return {"user": {"id": name.lower(), "name": name}, "state": state}


def payload(entity):
    return entity["entity_payload"]


def custom_fields(entity):
    return {field["key"]: field for field in payload(entity)["custom_fields"]}


class ParseMergeRequestUrlTest(unittest.TestCase):
    def test_parses_each_kind_of_link(self):
        cases = {
            "": MergeRequestLink("group/sub/project", "123"),
            "/": MergeRequestLink("group/sub/project", "123"),
            "/diffs": MergeRequestLink("group/sub/project", "123"),
            "/diffs#abc123_10_12": MergeRequestLink("group/sub/project", "123"),
            "#note_456": MergeRequestLink("group/sub/project", "123", note_id="456"),
            "/diffs#note_456": MergeRequestLink("group/sub/project", "123", note_id="456"),
            f"/diffs?commit_id={SHA}": MergeRequestLink("group/sub/project", "123", commit_sha=SHA),
            f"/diffs?commit_id={SHA}#note_9": MergeRequestLink("group/sub/project", "123", note_id="9"),
            "/diffs?commit_id=../../etc": MergeRequestLink("group/sub/project", "123"),
        }
        for suffix, expected in cases.items():
            with self.subTest(suffix=suffix):
                self.assertEqual(parse_merge_request_url(BASE + suffix), expected)

    def test_rejects_non_merge_request_urls(self):
        for url in [
            "https://gitlab.com/group/project/-/issues/7",
            "https://gitlab.com/group/project/-/merge_requests",
            "https://gitlab.com/group/project/-/merge_requests/7abc",
            "https://gitlab.com/group/project/-/merge_requests/7/diffs/extra",
            "http://gitlab.com/group/project/-/merge_requests/7",
            "https://evil.example/gitlab.com/group/project/-/merge_requests/7",
        ]:
            with self.subTest(url=url):
                self.assertIsNone(parse_merge_request_url(url))


GRAPHQL_MERGE_REQUEST = {
    "id": "gid://gitlab/MergeRequest/98765",
    "iid": "123",
    "title": "Fix the <thing>",
    "description": "Line one",
    "state": "opened",
    "webUrl": BASE,
    "updatedAt": "2026-01-02T03:04:05Z",
    "approved": False,
    "approvedBy": {"nodes": []},
    "labels": {"nodes": [{"title": "Blocked"}]},
    "diffStatsSummary": {"additions": 1234, "deletions": 56},
    "assignees": {"nodes": [{"name": "Ada", "avatarUrl": "/uploads/ada.png", "webUrl": "https://gitlab.com/ada"}]},
    "reviewers": {
        "nodes": [
            {
                "name": "Grace",
                "avatarUrl": "https://secure.gravatar.com/avatar/grace",
                "webUrl": "https://gitlab.com/grace",
                "mergeRequestInteraction": {"reviewState": "REQUESTED_CHANGES"},
            },
            {"name": "Bob", "avatarUrl": None, "webUrl": "https://gitlab.com/bob", "mergeRequestInteraction": None},
        ]
    },
}


class MergeRequestFromGraphqlTest(unittest.TestCase):
    def test_maps_graphql_fields_to_card_fields(self):
        merge_request = merge_request_from_graphql(GRAPHQL_MERGE_REQUEST)

        self.assertEqual(merge_request["id"], "98765")
        self.assertEqual(merge_request["labels"], ["Blocked"])
        self.assertEqual(merge_request["diff_stats"], {"additions": 1234, "deletions": 56})
        self.assertEqual(
            merge_request["assignees"],
            [{"name": "Ada", "avatar_url": "https://gitlab.com/uploads/ada.png", "web_url": "https://gitlab.com/ada"}],
        )
        self.assertEqual(merge_request["reviewers"][0]["avatar_url"], "https://secure.gravatar.com/avatar/grace")
        self.assertIsNone(merge_request["reviewers"][1]["avatar_url"])
        self.assertEqual(merge_request["reviews"], [{"state": "requested_changes"}, {"state": ""}])

    def test_builds_a_card_from_graphql(self):
        entity = merge_request_entity(BASE, merge_request_from_graphql(GRAPHQL_MERGE_REQUEST))

        self.assertEqual(entity["external_ref"], {"id": "98765", "type": "merge_request"})
        self.assertEqual(payload(entity)["attributes"]["display_id"], "!123")
        self.assertEqual(payload(entity)["attributes"]["metadata_last_modified"], 1767323045)
        self.assertEqual(payload(entity)["fields"]["status"]["value"], "Changes requested")
        self.assertEqual(custom_fields(entity)["changes"]["value"], "+1,234 −56")
        self.assertEqual(custom_fields(entity)["blocked"]["value"], "Blocked")
        self.assertEqual(custom_fields(entity)["reviewers"]["label"], "Reviewers")


class MergeRequestStatusTest(unittest.TestCase):
    def test_statuses(self):
        approved = {"approved": True, "approved_by": [{"user": {"name": "Alan"}}]}
        cases = [
            ("Merged", {"state": "merged", "approvals": None}),
            ("Closed", {"state": "closed", "approvals": None}),
            ("Open", {}),
            ("Open", {"reviews": [review("Bob", "reviewed")]}),
            ("Open", {"approvals": {"approved": True, "approved_by": []}}),
            ("Review requested", {"reviews": [review("Bob", "unreviewed")], "draft": True}),
            ("Approved", {"reviews": [review("Alan", "approved"), review("Bob", "unreviewed")], "approvals": approved}),
            ("Changes requested", {"reviews": [review("Grace", "requested_changes")], "approvals": approved}),
        ]
        for status, overrides in cases:
            with self.subTest(status=status, overrides=overrides):
                self.assertEqual(merge_request_status(merge_request(**overrides)), status)


class ChangesFieldTest(unittest.TestCase):
    def test_shows_diff_stat_as_a_gray_chip(self):
        merge_request_changes = custom_fields(merge_request_entity(BASE, merge_request()))["changes"]
        commit_changes = custom_fields(commit_entity(BASE, merge_request(), commit()))["changes"]
        self.assertEqual(
            merge_request_changes,
            {"key": "changes", "label": "Changes", "type": "string", "value": "+1,234 −56", "tag_color": "gray"},
        )
        self.assertEqual(commit_changes["value"], "+12 −3")

    def test_omits_changes_without_diff_stats(self):
        self.assertNotIn("changes", custom_fields(merge_request_entity(BASE, merge_request(diff_stats=None))))
        self.assertNotIn("changes", custom_fields(commit_entity(BASE, merge_request(), commit(stats=None))))

    def test_puts_description_last(self):
        self.assertEqual(
            payload(commit_entity(BASE, merge_request(), commit()))["display_order"],
            ["changes", "created_by", "date_created", "merge_request", "description"],
        )


class MergeRequestEntityTest(unittest.TestCase):
    def test_builds_task_entity(self):
        entity = merge_request_entity(BASE, merge_request(labels=["Blocked"]))
        attributes = payload(entity)["attributes"]

        self.assertEqual(entity["app_unfurl_url"], BASE)
        self.assertEqual(entity["external_ref"], {"id": "98765", "type": "merge_request"})
        self.assertEqual(attributes["title"], {"text": "Fix the <thing>"})
        self.assertEqual(attributes["display_id"], "!123")
        self.assertEqual(attributes["metadata_last_modified"], 1767323045)
        self.assertEqual(
            payload(entity)["fields"],
            {
                "status": {"value": "Open", "tag_color": "gray"},
                "description": {"value": "Line one\n\nline   two & more", "format": "markdown", "long": True},
            },
        )
        self.assertEqual(payload(entity)["display_order"], ["status", "blocked", "changes", "assignees", "description"])
        self.assertEqual(attributes["product_name"], "GitLab")
        self.assertEqual(
            custom_fields(entity)["assignees"],
            {
                "key": "assignees",
                "label": "Assignee",
                "type": "array",
                "item_type": "slack#/types/user",
                "value": [user_chip("Ada")],
            },
        )
        self.assertEqual(custom_fields(entity)["blocked"]["value"], "Blocked")

    def test_pluralizes_user_labels(self):
        one = custom_fields(merge_request_entity(BASE, merge_request(reviewers=[gitlab_user("Bob")])))
        self.assertEqual((one["assignees"]["label"], one["reviewers"]["label"]), ("Assignee", "Reviewer"))

        people = [gitlab_user("Bob"), gitlab_user("Grace")]
        many = custom_fields(merge_request_entity(BASE, merge_request(assignees=people, reviewers=people)))
        self.assertEqual((many["assignees"]["label"], many["reviewers"]["label"]), ("Assignees", "Reviewers"))
        self.assertEqual(many["reviewers"]["value"], [user_chip("Bob"), user_chip("Grace")])

    def test_user_chip_without_avatar(self):
        assignee = {"name": "Ada", "avatar_url": None, "web_url": None}
        chip = custom_fields(merge_request_entity(BASE, merge_request(assignees=[assignee])))["assignees"]["value"][0]
        self.assertEqual(chip, {"type": "slack#/types/user", "user": {"text": "Ada"}})

    def test_omits_empty_optional_fields(self):
        entity = merge_request_entity(BASE, merge_request(description=None, assignees=[], diff_stats=None))
        self.assertEqual(payload(entity)["attributes"]["display_id"], "!123")
        self.assertEqual(list(custom_fields(entity)), ["assignees"])
        self.assertEqual(payload(entity)["display_order"], ["status", "assignees"])
        self.assertEqual(custom_fields(entity)["assignees"]["value"], "Unassigned")

    def test_keeps_descriptions_up_to_slacks_text_limit(self):
        def description(text):
            return payload(merge_request_entity(BASE, merge_request(description=text)))["fields"]["description"]

        self.assertEqual(description("x" * 3000)["value"], "x" * 3000)
        self.assertEqual(len(description("x" * 5000)["value"]), 3000)
        self.assertTrue(description("x" * 5000)["value"].endswith("…"))


class CommentEntityTest(unittest.TestCase):
    def test_builds_comment_with_merge_request(self):
        entity = comment_entity(BASE + "#note_4367497801", merge_request(), note())
        attributes = payload(entity)["attributes"]

        self.assertEqual(attributes["title"], {"text": "Comment by Grace"})
        self.assertEqual(attributes["display_type"], "Comment")
        self.assertEqual(attributes["display_id"], "on !123")
        self.assertEqual(entity["external_ref"], {"id": "4367497801", "type": "merge_request_note"})
        self.assertEqual(payload(entity)["fields"]["description"]["value"], "Should this be `None`?")
        self.assertEqual(custom_fields(entity)["merge_request"]["value"], "!123 Fix the <thing>")
        self.assertEqual(custom_fields(entity)["merge_request"]["link"], BASE)
        self.assertEqual(payload(entity)["display_order"], ["merge_request", "date_created", "description"])


class CommitEntityTest(unittest.TestCase):
    def test_builds_commit_with_message_author_and_diff_stat(self):
        entity = commit_entity(f"{BASE}/diffs?commit_id={SHA}", merge_request(), commit())
        attributes = payload(entity)["attributes"]

        self.assertEqual(attributes["title"], {"text": "Add the thing"})
        self.assertEqual(attributes["display_type"], "Commit")
        self.assertEqual(attributes["display_id"], "5c6bb83e")
        self.assertEqual(entity["external_ref"], {"id": SHA, "type": "commit"})
        self.assertEqual(payload(entity)["fields"]["description"]["value"], "Because we needed it.")
        self.assertEqual(payload(entity)["fields"]["created_by"]["user"], {"text": "Ada"})

    def test_passes_author_email_so_slack_can_match_the_user(self):
        entity = commit_entity(BASE, merge_request(), commit(author_email="ada@example.com"))
        self.assertEqual(payload(entity)["fields"]["created_by"]["user"], {"text": "Ada", "email": "ada@example.com"})

    def test_omits_description_for_single_line_message(self):
        entity = commit_entity(BASE, merge_request(), commit(message="Add the thing"))
        self.assertNotIn("description", payload(entity)["fields"])


if __name__ == "__main__":
    unittest.main()
