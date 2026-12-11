import json
from datetime import datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from django.test import override_settings

from common.tests.utils import mocked_json_response
from occurrences.models import PalvelutarjotinEvent
from occurrences.sample_linked_events_service import (
    DEFAULT_KEYWORD_ID,
    DEFAULT_PLACE_ID,
    SampleLinkedEventsService,
)

HELSINKI_TZ = ZoneInfo("Europe/Helsinki")


class TestSampleLinkedEventsService:
    def test_resolve_place_with_explicit_id(self):
        client = Mock(root="http://testserver/v1/")
        service = SampleLinkedEventsService(client=client)

        place_id, place_uri = service.resolve_place("tprek:7259")

        assert place_id == "tprek:7259"
        assert place_uri == "http://testserver/v1/place/tprek:7259/"
        client.list.assert_not_called()

    def test_resolve_place_fetches_from_api_with_show_all_places(self):
        client = Mock(root="http://testserver/v1/")
        client.list.return_value = mocked_json_response(
            data={
                "data": [
                    {
                        "id": "local-kultus:oodi",
                        "@id": "http://testserver/v1/place/local-kultus:oodi/",
                    }
                ]
            },
            status_code=200,
        )
        service = SampleLinkedEventsService(client=client)

        place_id, place_uri = service.resolve_place()

        assert place_id == "local-kultus:oodi"
        assert place_uri == "http://testserver/v1/place/local-kultus:oodi/"
        client.list.assert_called_once_with(
            "place",
            {"page_size": 1, "show_all_places": "true"},
            is_event_staff=True,
        )

    def test_resolve_place_falls_back_when_empty(self):
        client = Mock(root="http://testserver/v1/")
        client.list.return_value = mocked_json_response(
            data={"data": []}, status_code=200
        )
        service = SampleLinkedEventsService(client=client)

        place_id, place_uri = service.resolve_place()

        assert place_id == DEFAULT_PLACE_ID
        assert place_uri == f"http://testserver/v1/place/{DEFAULT_PLACE_ID}/"

    def test_resolve_keywords_with_explicit_id(self):
        client = Mock(root="http://testserver/v1/")
        service = SampleLinkedEventsService(client=client)

        uris = service.resolve_keywords("yso:p1235")

        assert uris == ["http://testserver/v1/keyword/yso:p1235/"]
        client.retrieve.assert_not_called()
        client.list.assert_not_called()

    @override_settings(
        KEYWORD_SET_ID_MAPPING={
            "TARGET_GROUP": "kultus:target_groups",
            "CATEGORY": "kultus:categories",
        }
    )
    def test_resolve_keywords_from_keyword_sets(self):
        client = Mock(root="http://testserver/v1/")
        client.retrieve.side_effect = [
            mocked_json_response(
                data={"keywords": [{"@id": "http://testserver/v1/keyword/yso:p1/"}]},
                status_code=200,
            ),
            mocked_json_response(
                data={"keywords": [{"@id": "http://testserver/v1/keyword/yso:p2/"}]},
                status_code=200,
            ),
        ]
        service = SampleLinkedEventsService(client=client)

        uris = service.resolve_keywords()

        assert uris == [
            "http://testserver/v1/keyword/yso:p1/",
            "http://testserver/v1/keyword/yso:p2/",
        ]
        client.list.assert_not_called()

    @override_settings(KEYWORD_SET_ID_MAPPING={})
    def test_resolve_keywords_falls_back_to_list_and_default(self):
        client = Mock(root="http://testserver/v1/")
        client.list.return_value = mocked_json_response(
            data={"data": [{"@id": "http://testserver/v1/keyword/yso:p99/"}]},
            status_code=200,
        )
        service = SampleLinkedEventsService(client=client)

        assert service.resolve_keywords() == ["http://testserver/v1/keyword/yso:p99/"]
        client.list.assert_called_once_with(
            "keyword",
            {"page_size": 1, "show_all_keywords": "true"},
            is_event_staff=True,
        )

        client.list.return_value = mocked_json_response(
            data={"data": []}, status_code=200
        )
        assert service.resolve_keywords() == [
            f"http://testserver/v1/keyword/{DEFAULT_KEYWORD_ID}/"
        ]

    def test_create_draft_event_builds_payload_and_returns_id(self):
        client = Mock(root="http://testserver/v1/")
        client.create.return_value = mocked_json_response(
            data={"id": "kultus:draft-1"}, status_code=201
        )
        service = SampleLinkedEventsService(client=client)

        event_id = service.create_draft_event(
            publisher_id="ahjo:u4804001010",
            name={"fi": "Testi", "sv": "Test", "en": "Test"},
            short_description={"fi": "Lyhyt", "sv": "Short", "en": "Short"},
            description={
                "fi": "<p>Kuvaus</p>",
                "sv": "<p>Desc</p>",
                "en": "<p>Desc</p>",
            },
            start_time=datetime(2026, 12, 20, 9, 0, tzinfo=HELSINKI_TZ),
            end_time=datetime(2026, 12, 20, 11, 0, tzinfo=HELSINKI_TZ),
            place_uri="http://testserver/v1/place/tprek:7259/",
            keyword_uris=["http://testserver/v1/keyword/yso:p1235/"],
            language_ids=["fi"],
        )

        assert event_id == "kultus:draft-1"
        resource, raw_body = client.create.call_args[0]
        assert resource == "event"
        payload = json.loads(raw_body)
        assert payload["publisher"] == "ahjo:u4804001010"
        assert (
            payload["publication_status"]
            == PalvelutarjotinEvent.PUBLICATION_STATUS_DRAFT
        )
        assert payload["location"] == {"@id": "http://testserver/v1/place/tprek:7259/"}
        assert payload["keywords"] == [
            {"@id": "http://testserver/v1/keyword/yso:p1235/"}
        ]
        assert payload["in_language"] == [{"@id": "http://testserver/v1/language/fi/"}]
        assert payload["offers"] == [{"is_free": True}]
