from datetime import datetime
from typing import Iterable, Optional

from django.conf import settings

from common.utils import format_linked_event_datetime
from occurrences.event_api_services import LinkedEventsService
from occurrences.models import PalvelutarjotinEvent

# Fallback LinkedEvents place ID (City of Helsinki's standard online/virtual
# location) used only when no --place-id is given and LinkedEvents returns no
# places.
DEFAULT_PLACE_ID = "helsinki:internet"

# Fallback YSO keyword ID ("exhibitions" / "näyttelyt" / "utställningar",
# http://www.yso.fi/onto/yso/p5121) used only when no --keyword-id is given and
# neither KEYWORD_SET_ID_MAPPING nor the LinkedEvents keyword list yields a
# keyword.
DEFAULT_KEYWORD_ID = "yso:p5121"

# Keys in settings.KEYWORD_SET_ID_MAPPING queried first so sample events get a
# Kultus target group and category keyword and work with UI search filters.
PREFERRED_KEYWORD_SET_KEYS = ("TARGET_GROUP", "CATEGORY")


class SampleLinkedEventsService(LinkedEventsService):
    """Sample-data LinkedEvents helpers for development seeding commands.

    Kept as a separate subclass of ``LinkedEventsService`` so sample-data
    heuristics (such as picking the first available place/keyword or falling
    back to default Helsinki IDs) stay isolated from production logic in
    ``occurrences.event_api_services``.
    """

    def resolve_place(
        self,
        place_id: Optional[str] = None,
        default_place_id: str = DEFAULT_PLACE_ID,
    ) -> tuple[str, str]:
        if place_id:
            return place_id, self.build_resource_uri("place", place_id)

        response = self.client.list(
            "place",
            {"page_size": 1, "show_all_places": "true"},
            is_event_staff=True,
        )
        if response.status_code == 200:
            data = response.json().get("data", [])
            if data:
                first_place = data[0]
                return first_place["id"], first_place["@id"]

        return default_place_id, self.build_resource_uri("place", default_place_id)

    def resolve_keywords(
        self,
        keyword_id: Optional[str] = None,
        keyword_set_keys: tuple[str, ...] = PREFERRED_KEYWORD_SET_KEYS,
        default_keyword_id: str = DEFAULT_KEYWORD_ID,
    ) -> list[str]:
        if keyword_id:
            return [self.build_resource_uri("keyword", keyword_id)]

        keyword_uris = (
            self._resolve_keywords_from_sets(keyword_set_keys)
            or self._resolve_first_keyword()
        )
        return keyword_uris or [self.build_resource_uri("keyword", default_keyword_id)]

    def _resolve_keywords_from_sets(
        self, keyword_set_keys: tuple[str, ...]
    ) -> list[str]:
        keyword_set_mapping = getattr(settings, "KEYWORD_SET_ID_MAPPING", {}) or {}
        uris = [
            uri
            for set_key in keyword_set_keys
            if (keyword_set_id := keyword_set_mapping.get(set_key))
            and (uri := self._fetch_first_keyword_uri_from_set(keyword_set_id))
        ]
        return list(dict.fromkeys(uris))

    def _fetch_first_keyword_uri_from_set(self, keyword_set_id: str) -> Optional[str]:
        response = self.client.retrieve(
            "keyword_set",
            keyword_set_id,
            params={"include": "keywords"},
            is_event_staff=True,
        )
        if response.status_code != 200:
            return None
        keywords = response.json().get("keywords", [])
        if not keywords:
            return None
        first_kw = keywords[0]
        return first_kw["@id"] if isinstance(first_kw, dict) else first_kw

    def _resolve_first_keyword(self) -> list[str]:
        response = self.client.list(
            "keyword",
            {"page_size": 1, "show_all_keywords": "true"},
            is_event_staff=True,
        )
        if response.status_code != 200:
            return []
        data = response.json().get("data", [])
        return [data[0]["@id"]] if data else []

    def create_draft_event(
        self,
        *,
        publisher_id: str,
        name: dict[str, str],
        short_description: dict[str, str],
        description: dict[str, str],
        start_time: datetime,
        end_time: datetime,
        place_uri: str,
        keyword_uris: list[str],
        language_ids: Iterable[str],
    ) -> str:
        in_language = [
            {"@id": self.build_resource_uri("language", lang_id)}
            for lang_id in language_ids
        ] or [{"@id": self.build_resource_uri("language", "fi")}]

        payload = {
            "publisher": publisher_id,
            "publication_status": PalvelutarjotinEvent.PUBLICATION_STATUS_DRAFT,
            "event_status": "EventScheduled",
            "name": name,
            "short_description": short_description,
            "description": description,
            "start_time": format_linked_event_datetime(start_time),
            "end_time": format_linked_event_datetime(end_time),
            "location": {"@id": place_uri},
            "keywords": [{"@id": uri} for uri in keyword_uris],
            "offers": [{"is_free": True}],
            "in_language": in_language,
        }
        return self.create_event(payload)
