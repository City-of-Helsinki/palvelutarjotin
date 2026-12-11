from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models.signals import m2m_changed
from django.utils import timezone
from factory.django import mute_signals

from occurrences.factories import (
    EnrolmentFactory,
    OccurrenceFactory,
    PalvelutarjotinEventFactory,
    StudyGroupFactory,
)
from occurrences.models import (
    Enrolment,
    Language,
    Occurrence,
    PalvelutarjotinEvent,
    StudyLevel,
)
from occurrences.sample_linked_events_service import SampleLinkedEventsService
from organisations.factories import PersonFactory
from organisations.models import Organisation, Person
from palvelutarjotin.exceptions import LinkedEventsApiError

HELSINKI_TZ = ZoneInfo("Europe/Helsinki")
DEFAULT_SEATS = 30


@dataclass(frozen=True)
class EnrolmentSpec:
    group_size: int
    amount_of_adult: int
    status: str


@dataclass(frozen=True)
class OccurrenceSpec:
    day_offset: int
    amount_of_seats: int = DEFAULT_SEATS
    enrolments: tuple[EnrolmentSpec, ...] = ()


@dataclass(frozen=True)
class EventSpec:
    key: str
    summary: str
    name_fi: str
    name_en: str
    short_description_fi: str
    short_description_en: str
    description_fi: str
    description_en: str
    published: bool
    auto_acceptance: bool
    enrolment_start_offset_days: int
    enrolment_end_days: int
    occurrences: tuple[OccurrenceSpec, ...]


EVENT_SPECS: dict[str, EventSpec] = {
    spec.key: spec
    for spec in (
        EventSpec(
            key="unpublished_past",
            summary="Unpublished draft event in the past (3 occurrences)",
            name_fi="Luonnostapahtuma menneisyydessä",
            name_en="Unpublished past event",
            short_description_fi="Julkaisematon esimerkkitapahtuma menneisyydessä.",
            short_description_en="Unpublished sample event in the past.",
            description_fi="<p>Julkaisematon luonnostapahtuma menneisyydessä.</p>",
            description_en=(
                "<p>Unpublished draft event with occurrences in the past.</p>"
            ),
            published=False,
            auto_acceptance=False,
            enrolment_start_offset_days=-30,
            enrolment_end_days=2,
            occurrences=(
                OccurrenceSpec(day_offset=-14),
                OccurrenceSpec(day_offset=-12),
                OccurrenceSpec(day_offset=-10),
            ),
        ),
        EventSpec(
            key="unpublished_future",
            summary="Unpublished draft event in the future (3 occurrences)",
            name_fi="Luonnostapahtuma tulevaisuudessa",
            name_en="Unpublished future event",
            short_description_fi="Julkaisematon esimerkkitapahtuma tulevaisuudessa.",
            short_description_en="Unpublished sample event in the future.",
            description_fi="<p>Julkaisematon luonnostapahtuma tulevaisuudessa.</p>",
            description_en=(
                "<p>Unpublished draft event with occurrences in the future.</p>"
            ),
            published=False,
            auto_acceptance=False,
            enrolment_start_offset_days=-1,
            enrolment_end_days=2,
            occurrences=(
                OccurrenceSpec(day_offset=14),
                OccurrenceSpec(day_offset=16),
                OccurrenceSpec(day_offset=18),
            ),
        ),
        EventSpec(
            key="published_auto_approval",
            summary=(
                "Published enrollable event with automatic approval "
                "(3 occurrences, 1 full, seats left)"
            ),
            name_fi="Julkaistu tapahtuma (automaattinen hyväksyntä)",
            name_en="Published event (automatic approval)",
            short_description_fi="Julkaistu tapahtuma automaattisella hyväksynnällä.",
            short_description_en="Published enrollable event with automatic approval.",
            description_fi=(
                "<p>Julkaistu tapahtuma automaattisella hyväksynnällä. "
                "Ilmoittautuminen on käynnissä ja paikkoja on vielä jäljellä.</p>"
            ),
            description_en=(
                "<p>Published event with automatic approval. "
                "Enrolment is open with seats remaining and one full occurrence.</p>"
            ),
            published=True,
            auto_acceptance=True,
            enrolment_start_offset_days=-7,
            enrolment_end_days=1,
            occurrences=(
                # Full occurrence: 15 + 15 = 30 / 30 seats
                OccurrenceSpec(
                    day_offset=14,
                    amount_of_seats=DEFAULT_SEATS,
                    enrolments=(
                        EnrolmentSpec(
                            group_size=14,
                            amount_of_adult=1,
                            status=Enrolment.STATUS_APPROVED,
                        ),
                        EnrolmentSpec(
                            group_size=14,
                            amount_of_adult=1,
                            status=Enrolment.STATUS_APPROVED,
                        ),
                    ),
                ),
                # Partially enrolled: 12 / 30 seats
                OccurrenceSpec(
                    day_offset=16,
                    amount_of_seats=DEFAULT_SEATS,
                    enrolments=(
                        EnrolmentSpec(
                            group_size=10,
                            amount_of_adult=2,
                            status=Enrolment.STATUS_APPROVED,
                        ),
                    ),
                ),
                # Partially enrolled: 9 / 30 seats
                OccurrenceSpec(
                    day_offset=18,
                    amount_of_seats=DEFAULT_SEATS,
                    enrolments=(
                        EnrolmentSpec(
                            group_size=8,
                            amount_of_adult=1,
                            status=Enrolment.STATUS_APPROVED,
                        ),
                    ),
                ),
            ),
        ),
        EventSpec(
            key="published_manual_approval",
            summary=(
                "Published enrollable event with manual approval "
                "(3 occurrences, 1 full, seats left)"
            ),
            name_fi="Julkaistu tapahtuma (manuaalinen hyväksyntä)",
            name_en="Published event (manual approval)",
            short_description_fi="Julkaistu tapahtuma manuaalisella hyväksynnällä.",
            short_description_en="Published enrollable event with manual approval.",
            description_fi=(
                "<p>Julkaistu tapahtuma manuaalisella hyväksynnällä. "
                "Ilmoittautuminen on käynnissä ja paikkoja on vielä jäljellä.</p>"
            ),
            description_en=(
                "<p>Published event with manual approval. "
                "Enrolment is open with seats remaining and one full occurrence.</p>"
            ),
            published=True,
            auto_acceptance=False,
            enrolment_start_offset_days=-7,
            enrolment_end_days=1,
            occurrences=(
                # Full occurrence: 15 approved + 15 pending = 30 / 30 seats
                OccurrenceSpec(
                    day_offset=15,
                    amount_of_seats=DEFAULT_SEATS,
                    enrolments=(
                        EnrolmentSpec(
                            group_size=14,
                            amount_of_adult=1,
                            status=Enrolment.STATUS_APPROVED,
                        ),
                        EnrolmentSpec(
                            group_size=14,
                            amount_of_adult=1,
                            status=Enrolment.STATUS_PENDING,
                        ),
                    ),
                ),
                # Partially enrolled: 12 pending / 30 seats
                OccurrenceSpec(
                    day_offset=17,
                    amount_of_seats=DEFAULT_SEATS,
                    enrolments=(
                        EnrolmentSpec(
                            group_size=10,
                            amount_of_adult=2,
                            status=Enrolment.STATUS_PENDING,
                        ),
                    ),
                ),
                # Partially enrolled: 7 approved / 30 seats
                OccurrenceSpec(
                    day_offset=19,
                    amount_of_seats=DEFAULT_SEATS,
                    enrolments=(
                        EnrolmentSpec(
                            group_size=6,
                            amount_of_adult=1,
                            status=Enrolment.STATUS_APPROVED,
                        ),
                    ),
                ),
            ),
        ),
    )
}

EVENT_PRESETS: dict[str, tuple[str, ...]] = {
    "basic": (
        "unpublished_past",
        "unpublished_future",
        "published_auto_approval",
        "published_manual_approval",
    ),
}


class Command(BaseCommand):
    help = (
        "Create sample events in both LinkedEvents and Kultus DB using FactoryBoy. "
        "Pass --preset <name> or --events <key ...> to select what to create, "
        "or --list to see available options."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--preset",
            type=str,
            choices=list(EVENT_PRESETS.keys()),
            default=None,
            help="Named bundle of sample events to create (e.g. 'basic').",
        )
        parser.add_argument(
            "--events",
            nargs="+",
            choices=list(EVENT_SPECS.keys()),
            default=None,
            help="One or more individual sample event keys to create.",
        )
        parser.add_argument(
            "--list",
            action="store_true",
            default=False,
            dest="list_options",
            help="List available presets and event keys without creating anything.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            default=False,
            help="Allow running when settings.DEBUG is False.",
        )
        parser.add_argument(
            "--organisation-id",
            type=int,
            default=None,
            help=(
                "ID of an existing Organisation to attach events to "
                "(defaults to the first Organisation in the database)."
            ),
        )
        parser.add_argument(
            "--place-id",
            type=str,
            default=None,
            help=(
                "LinkedEvents place ID to use for events and occurrences "
                "(defaults to the first place returned by LinkedEvents API)."
            ),
        )
        parser.add_argument(
            "--keyword-id",
            type=str,
            default=None,
            help=(
                "LinkedEvents keyword ID to use for events "
                "(defaults to keywords resolved from KEYWORD_SET_ID_MAPPING "
                "or LinkedEvents API)."
            ),
        )
        parser.add_argument(
            "--prefix",
            type=str,
            default="",
            help="Optional prefix prepended to created event names.",
        )

    def handle(self, *args, **options):
        if options["list_options"]:
            self._print_available_options()
            return

        selected_specs = self._resolve_selected_specs(
            options["preset"], options["events"]
        )

        if not settings.DEBUG and not options["force"]:
            raise CommandError(
                "Refusing to create sample events when settings.DEBUG is False. "
                "Pass --force to override."
            )

        linked_events = SampleLinkedEventsService()
        organisation = self._get_organisation(options["organisation_id"])
        contact_person = self._get_or_create_contact_person(organisation)
        place_id, place_uri = linked_events.resolve_place(options["place_id"])
        keyword_uris = linked_events.resolve_keywords(options["keyword_id"])
        languages = self._get_default_languages()
        study_levels = list(StudyLevel.objects.all()[:1])
        prefix = options["prefix"].strip()
        now = timezone.now()

        self.stdout.write(
            f"Using organisation: {organisation.name} "
            f"(id={organisation.pk}, publisher_id={organisation.publisher_id})"
        )
        self.stdout.write(f"Using LinkedEvents place: {place_id} ({place_uri})")
        self.stdout.write(f"Using LinkedEvents keywords: {', '.join(keyword_uris)}")

        created_events: list[tuple[EventSpec, PalvelutarjotinEvent]] = []
        for spec in selected_specs:
            p_event = self._create_event_from_spec(
                linked_events=linked_events,
                spec=spec,
                organisation=organisation,
                contact_person=contact_person,
                place_id=place_id,
                place_uri=place_uri,
                keyword_uris=keyword_uris,
                languages=languages,
                study_levels=study_levels,
                prefix=prefix,
                now=now,
            )
            created_events.append((spec, p_event))

        self.stdout.write(
            self.style.SUCCESS(f"\nCreated {len(created_events)} events:")
        )
        for spec, p_event in created_events:
            status_label = "published" if spec.published else "draft"
            approval_label = "auto" if spec.auto_acceptance else "manual"
            self.stdout.write(
                f"  - [{spec.key}] {p_event.linked_event_id} "
                f"(p_event.id={p_event.pk}, {status_label}, approval={approval_label})"
            )
            for occ in p_event.occurrences.order_by("start_time"):
                self.stdout.write(
                    f"      occurrence {occ.pk}: "
                    f"{occ.start_time.astimezone(HELSINKI_TZ):%Y-%m-%d %H:%M} - "
                    f"{occ.end_time.astimezone(HELSINKI_TZ):%H:%M} | "
                    f"seats {occ.seats_taken}/{occ.amount_of_seats} | "
                    f"enrolments={occ.enrolments.count()}"
                )

    def _print_available_options(self) -> None:
        self.stdout.write("Available presets (--preset):")
        for preset_name, event_keys in EVENT_PRESETS.items():
            self.stdout.write(f"  - {preset_name}: {', '.join(event_keys)}")

        self.stdout.write("\nAvailable individual events (--events):")
        for key, spec in EVENT_SPECS.items():
            self.stdout.write(f"  - {key}: {spec.summary}")

    def _resolve_selected_specs(
        self, preset: Optional[str], event_keys: Optional[list[str]]
    ) -> list[EventSpec]:
        selected_keys: list[str] = []
        if preset:
            selected_keys.extend(EVENT_PRESETS[preset])
        if event_keys:
            selected_keys.extend(event_keys)

        # Deduplicate while preserving order
        unique_keys = list(dict.fromkeys(selected_keys))
        if not unique_keys:
            presets_str = ", ".join(EVENT_PRESETS.keys())
            events_str = ", ".join(EVENT_SPECS.keys())
            raise CommandError(
                "No events selected. Pass --preset <name> or --events <key ...> "
                "(or --list to view details).\n"
                f"  Presets: {presets_str}\n"
                f"  Events:  {events_str}"
            )

        return [EVENT_SPECS[key] for key in unique_keys]

    def _get_organisation(self, organisation_id: Optional[int]) -> Organisation:
        if organisation_id is not None:
            organisation = Organisation.objects.filter(pk=organisation_id).first()
            if not organisation:
                raise CommandError(
                    f"Organisation with id={organisation_id} does not exist."
                )
        else:
            organisation = Organisation.objects.first()
            if not organisation:
                raise CommandError(
                    "No Organisation found in the database. "
                    "Please create an Organisation first."
                )

        if not organisation.publisher_id or not str(organisation.publisher_id).strip():
            raise CommandError(
                f"Organisation '{organisation.name}' (id={organisation.pk}) "
                "does not have a publisher_id set, which is required by LinkedEvents."
            )
        return organisation

    def _get_or_create_contact_person(self, organisation: Organisation) -> Person:
        person = organisation.persons.first()
        if person:
            return person
        return PersonFactory(organisations=[organisation])

    def _get_default_languages(self) -> list[Language]:
        fi_lang = Language.objects.filter(id="fi").first()
        if fi_lang:
            return [fi_lang]
        first_lang = Language.objects.first()
        return [first_lang] if first_lang else []

    def _build_occurrence_times(
        self, now: datetime, day_offset: int
    ) -> tuple[datetime, datetime]:
        base_local = now.astimezone(HELSINKI_TZ) + timedelta(days=day_offset)
        start_time = base_local.replace(hour=9, minute=0, second=0, microsecond=0)
        end_time = base_local.replace(hour=11, minute=0, second=0, microsecond=0)
        return start_time, end_time

    def _create_event_from_spec(
        self,
        *,
        linked_events: SampleLinkedEventsService,
        spec: EventSpec,
        organisation: Organisation,
        contact_person: Person,
        place_id: str,
        place_uri: str,
        keyword_uris: list[str],
        languages: list[Language],
        study_levels: list[StudyLevel],
        prefix: str,
        now: datetime,
    ) -> PalvelutarjotinEvent:
        occurrence_times = [
            self._build_occurrence_times(now, occ_spec.day_offset)
            for occ_spec in spec.occurrences
        ]
        event_start = occurrence_times[0][0]
        event_end = occurrence_times[-1][1]
        name_prefix = f"{prefix} " if prefix else ""

        try:
            linked_event_id = linked_events.create_draft_event(
                publisher_id=organisation.publisher_id,
                name={
                    "fi": f"{name_prefix}{spec.name_fi}",
                    "sv": f"{name_prefix}{spec.name_en}",
                    "en": f"{name_prefix}{spec.name_en}",
                },
                short_description={
                    "fi": spec.short_description_fi,
                    "sv": spec.short_description_en,
                    "en": spec.short_description_en,
                },
                description={
                    "fi": spec.description_fi,
                    "sv": spec.description_en,
                    "en": spec.description_en,
                },
                start_time=event_start,
                end_time=event_end,
                place_uri=place_uri,
                keyword_uris=keyword_uris,
                language_ids=[lang.id for lang in languages],
            )
        except LinkedEventsApiError as exc:
            raise CommandError(
                f"Failed to create LinkedEvents event for '{spec.key}': {exc}"
            ) from exc

        try:
            with transaction.atomic():
                p_event = PalvelutarjotinEventFactory(
                    linked_event_id=linked_event_id,
                    organisation=organisation,
                    contact_person=contact_person,
                    contact_email=contact_person.email_address,
                    contact_phone_number=contact_person.phone_number,
                    enrolment_start=now
                    + timedelta(days=spec.enrolment_start_offset_days),
                    enrolment_end_days=spec.enrolment_end_days,
                    needed_occurrences=1,
                    auto_acceptance=spec.auto_acceptance,
                    is_queueing_allowed=True,
                )

                for occ_spec, (start_time, end_time) in zip(
                    spec.occurrences, occurrence_times, strict=True
                ):
                    with mute_signals(m2m_changed):
                        occurrence = OccurrenceFactory(
                            p_event=p_event,
                            place_id=place_id,
                            start_time=start_time,
                            end_time=end_time,
                            min_group_size=1,
                            max_group_size=occ_spec.amount_of_seats,
                            amount_of_seats=occ_spec.amount_of_seats,
                            seat_type=Occurrence.OCCURRENCE_SEAT_TYPE_CHILDREN_COUNT,
                            cancelled=False,
                            contact_persons=[contact_person],
                            languages=languages,
                        )

                    for enrolment_spec in occ_spec.enrolments:
                        enrollee = PersonFactory(user=None)
                        study_group = StudyGroupFactory(
                            person=enrollee,
                            group_size=enrolment_spec.group_size,
                            amount_of_adult=enrolment_spec.amount_of_adult,
                            study_levels=study_levels,
                        )
                        EnrolmentFactory(
                            occurrence=occurrence,
                            study_group=study_group,
                            person=enrollee,
                            status=enrolment_spec.status,
                        )
        except Exception:
            linked_events.delete_event(linked_event_id)
            raise

        if spec.published:
            linked_events.publish_event(p_event)

        return p_event
