import json
import re
from io import StringIO
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
import responses
from dateutil.relativedelta import relativedelta
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.utils import timezone
from django.utils.timezone import localtime

from graphene_linked_events.utils import api_client
from occurrences.consts import (
    NOTIFICATION_TYPE_ALL,
    NOTIFICATION_TYPE_EMAIL,
    NOTIFICATION_TYPE_SMS,
)
from occurrences.factories import (
    EnrolmentFactory,
    OccurrenceFactory,
    PalvelutarjotinEventFactory,
    StudyGroupFactory,
)
from occurrences.models import Enrolment, PalvelutarjotinEvent
from occurrences.notification_services import notification_service
from organisations.factories import OrganisationFactory, PersonFactory
from organisations.models import EnrolleePersonalData, Person


@pytest.fixture
def retention_test_p_events(
    settings, mock_get_event_data, mock_create_event_data, mock_update_event_data
) -> dict[str, PalvelutarjotinEvent]:
    period = settings.PERSONAL_DATA_RETENTION_PERIOD_MONTHS
    too_old_1 = timezone.now() - relativedelta(months=period, days=1, minutes=60)
    too_old_2 = timezone.now() - relativedelta(months=period, days=1)
    still_valid_1 = timezone.now() - relativedelta(months=period, days=-1)
    still_valid_2 = timezone.now() - relativedelta(months=period, days=-1, minutes=60)

    # ### CONTACT INFO SHOULD BE DELETED FROM THESE 2

    too_old_event_1 = PalvelutarjotinEventFactory()
    OccurrenceFactory(p_event=too_old_event_1, start_time=too_old_1, end_time=too_old_2)

    too_old_event_2 = PalvelutarjotinEventFactory()
    PalvelutarjotinEvent.objects.filter(pk=too_old_event_2.pk).update(
        created_at=too_old_1
    )

    # ### THESE 5 SHOULD NOT BE AFFECTED

    event_3 = PalvelutarjotinEventFactory()
    OccurrenceFactory(p_event=event_3, start_time=still_valid_1, end_time=still_valid_2)

    event_4 = PalvelutarjotinEventFactory()
    OccurrenceFactory(p_event=event_4, start_time=too_old_1, end_time=still_valid_1)

    event_5 = PalvelutarjotinEventFactory()
    PalvelutarjotinEvent.objects.filter(pk=event_5.pk).update(
        contact_info_deleted_at=timezone.now()
    )
    OccurrenceFactory(p_event=event_5, start_time=too_old_1, end_time=too_old_2)

    event_6 = PalvelutarjotinEventFactory()
    OccurrenceFactory(p_event=event_6, start_time=too_old_1, end_time=too_old_2)
    OccurrenceFactory(p_event=event_6, start_time=still_valid_1, end_time=still_valid_2)

    event_7 = PalvelutarjotinEventFactory(created_at=still_valid_1)
    PalvelutarjotinEvent.objects.filter(pk=event_7.pk).update(created_at=still_valid_1)

    return {
        "too_old_event_1": too_old_event_1,
        "too_old_event_2": too_old_event_2,
        "event_3": event_3,
        "event_4": event_4,
        "event_5": event_5,
        "event_6": event_6,
        "event_7": event_7,
    }


@pytest.fixture
def retention_test_persons(
    retention_test_p_events,
    mock_get_event_data,
    mock_create_event_data,
    mock_update_event_data,
) -> dict[str, Person]:
    (
        too_old_contact_1,
        too_old_contact_2,
        no_enrolments_contact_3,
        contact_4,
        contact_5,
    ) = PersonFactory.create_batch(5, user=None)

    EnrolmentFactory(
        person=too_old_contact_1,
        occurrence=retention_test_p_events["too_old_event_1"]
        .occurrences.order_by("start_time")
        .last(),
    )

    EnrolmentFactory(
        occurrence=retention_test_p_events["too_old_event_1"]
        .occurrences.order_by("start_time")
        .last(),
        study_group__person=too_old_contact_2,
    )

    EnrolmentFactory(
        occurrence=retention_test_p_events["event_3"].occurrences.last(),
        person=contact_4,
    )
    EnrolmentFactory(
        occurrence=retention_test_p_events["event_3"].occurrences.last(),
        person=contact_5,
    )

    return {
        "too_old_contact_1": too_old_contact_1,
        "too_old_contact_2": too_old_contact_2,
        "no_enrolments_contact_3": no_enrolments_contact_3,
        "contact_4": contact_4,
        "contact_5": contact_5,
    }


class TestDeleteRetentionPeriodExceedingContactInfoCommand:
    @pytest.mark.parametrize(
        "flags",
        [
            pytest.param(
                {
                    "delete_event_contact_info": True,
                    "delete_enrollee_personal_data": False,
                },
                id="only_event_contact_info_flag",
            ),
        ],
    )
    @pytest.mark.parametrize("dry_run", [True, False], ids=["dry_run", "no_dry_run"])
    @pytest.mark.django_db
    def test_delete_retention_period_exceeding_contact_info_command(
        self,
        flags,
        dry_run,
        retention_test_p_events,
        retention_test_persons,
        mock_get_event_data,
    ):
        output = StringIO()
        too_old_event_1 = retention_test_p_events["too_old_event_1"]
        too_old_event_2 = retention_test_p_events["too_old_event_2"]
        event_5 = retention_test_p_events["event_5"]
        too_old_contact_1 = retention_test_persons["too_old_contact_1"]
        too_old_contact_2 = retention_test_persons["too_old_contact_2"]
        no_enrolments_contact_3 = retention_test_persons["no_enrolments_contact_3"]
        contact_4 = retention_test_persons["contact_4"]
        contact_5 = retention_test_persons["contact_5"]
        original_event_contact_count = (
            PalvelutarjotinEvent.objects.contact_info_retention_period_exceeded()
        ).count()
        original_person_count = EnrolleePersonalData.objects.all().count()

        call_command(
            "delete_retention_period_exceeding_contact_info",
            **flags,
            dry_run=dry_run,
            stdout=output,
        )

        # Should run all if all feature flags are True or none of them is True
        should_run_all = (
            (
                not flags.get("delete_event_contact_info", False)
                and not flags.get("delete_enrollee_personal_data", False)
            )
            or flags.get("delete_event_contact_info")
            and flags.get("delete_enrollee_personal_data")
        )
        should_delete_event_contact_info = (
            flags.get("delete_event_contact_info", False) or should_run_all
        )
        should_delete_enrollee_personal_data = (
            flags.get("delete_enrollee_personal_data", False) or should_run_all
        )

        expected_count_deleted_event_info = 2 if should_delete_event_contact_info else 0

        expected_count_deleted_persons = (
            3 if should_delete_enrollee_personal_data else 0
        )

        if should_delete_event_contact_info:
            if dry_run:
                assert (
                    PalvelutarjotinEvent.objects.contact_info_retention_period_exceeded().count()
                    == original_event_contact_count
                    == expected_count_deleted_event_info
                )
                output.seek(1)
                assert (
                    "Would delete contact info "
                    f"from {expected_count_deleted_event_info} event(s)"
                ) in output.read()
            else:
                events_with_deleted_contact_info = PalvelutarjotinEvent.objects.filter(
                    contact_info_deleted_at__isnull=False
                )
                assert (
                    events_with_deleted_contact_info.count()
                    == expected_count_deleted_event_info + 1  # there was 1 already
                )
                assert too_old_event_1 in events_with_deleted_contact_info
                assert too_old_event_2 in events_with_deleted_contact_info
                # this had already contact_info_deleted_at set
                assert event_5 in events_with_deleted_contact_info

                output.seek(1)
                assert (
                    "Deleted contact info "
                    f"from {expected_count_deleted_event_info} event(s)"
                ) in output.read()

                # Run the command again, expect no events to be affected
                call_command(
                    "delete_retention_period_exceeding_contact_info",
                    **flags,
                    stdout=output,
                )
                output.seek(1)
                assert "No events are exceeding the retention period." in output.read()
        else:
            assert (
                PalvelutarjotinEvent.objects.contact_info_retention_period_exceeded().count()
                == original_event_contact_count
            )

        persons = EnrolleePersonalData.objects.all()
        if should_delete_enrollee_personal_data:
            if dry_run:
                assert persons.count() == original_person_count
                output.seek(1)
                assert (
                    f"Would delete {expected_count_deleted_persons} person(s)."
                    in output.read()
                )
            else:
                assert (
                    persons.count()
                    == (original_person_count - expected_count_deleted_persons)
                    == 2
                )
                assert too_old_contact_1 not in persons
                assert too_old_contact_2 not in persons
                assert no_enrolments_contact_3 not in persons
                assert contact_4 in persons
                assert contact_5 in persons

                output.seek(1)
                assert (
                    f"Deleted {expected_count_deleted_persons} person(s)."
                    in output.read()
                )

                # Run the command again, expect no events to be affected
                call_command(
                    "delete_retention_period_exceeding_contact_info",
                    **flags,
                    stdout=output,
                )
                output.seek(1)
                assert (
                    "No personal data are exceeding the retention period."
                    in output.read()
                )
        else:
            assert persons.count() == original_person_count


class TestSendNotificationReminders:
    @override_settings(NOTIFICATION_SERVICE_SMS_ENABLED=True)
    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "enrolment_status,days,expected_sms_count",
        [
            # Only approved enrolments should be reminded of
            (Enrolment.STATUS_PENDING, 0, 0),
            (Enrolment.STATUS_CANCELLED, 0, 0),
            (Enrolment.STATUS_DECLINED, 0, 0),
            # Expected SMS count is double the enrolment count because
            # one SMS for study_group.person and another for enrolment.person
            (Enrolment.STATUS_APPROVED, 0, 3 * 2),  # 1st day's enrolments x 2
            (Enrolment.STATUS_APPROVED, 1, 4 * 2),  # 2nd day's enrolments x 2
            (Enrolment.STATUS_APPROVED, 2, 5 * 2),  # 3rd day's enrolments x 2
            (Enrolment.STATUS_APPROVED, 3, 6 * 2),  # 4th day's enrolments x 2
            (Enrolment.STATUS_APPROVED, 4, 7 * 2),  # 5th day's enrolments x 2
        ],
    )
    def test_send_upcoming_occurrence_sms_reminders_command_count(
        self,
        mocked_responses,
        mock_get_event_data,
        notification_sms_template_occurrence_upcoming_en,
        notification_sms_template_occurrence_upcoming_fi,
        notification_sms_template_occurrence_upcoming_sv,
        enrolment_status: str,
        days: int,
        expected_sms_count: int,
    ):
        """
        Test send_upcoming_occurrence_sms_reminders command's sent SMS count
        """
        mocked_responses.assert_all_requests_are_fired = expected_sms_count > 0
        today = localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        start_times = [
            # 1st day: 3 occurrences
            today + relativedelta(days=0),
            today + relativedelta(days=0, hours=1),
            today + relativedelta(days=0, hours=23, minutes=59),
            # 2nd day: 4 occurrences
            today + relativedelta(days=1),
            today + relativedelta(days=1, hours=1),
            today + relativedelta(days=1, hours=2),
            today + relativedelta(days=1, hours=23, minutes=59),
            # 3rd day: 5 occurrences
            today + relativedelta(days=2),
            today + relativedelta(days=2, hours=1),
            today + relativedelta(days=2, hours=2),
            today + relativedelta(days=2, hours=3),
            today + relativedelta(days=2, hours=23, minutes=59),
            # 4th day: 6 occurrences
            today + relativedelta(days=3),
            today + relativedelta(days=3, hours=1),
            today + relativedelta(days=3, hours=2),
            today + relativedelta(days=3, hours=3),
            today + relativedelta(days=3, hours=4),
            today + relativedelta(days=3, hours=23, minutes=59),
            # 5th day: 7 occurrences
            today + relativedelta(days=4),
            today + relativedelta(days=4, hours=1),
            today + relativedelta(days=4, hours=2),
            today + relativedelta(days=4, hours=3),
            today + relativedelta(days=4, hours=4),
            today + relativedelta(days=4, hours=5),
            today + relativedelta(days=4, hours=23, minutes=59),
        ]

        for start_time in start_times:
            occurrence = OccurrenceFactory(
                start_time=start_time, end_time=start_time + relativedelta(days=1)
            )
            EnrolmentFactory(
                occurrence=occurrence,
                notification_type=NOTIFICATION_TYPE_SMS,
                status=enrolment_status,
            )

        mocked_responses.add(
            responses.POST,
            url=notification_service.url,
            body="{}",
            status=200,
            content_type="application/json",
        )

        call_command("send_upcoming_occurrence_sms_reminders", days=days)

        assert len(mocked_responses.calls) == expected_sms_count

    @override_settings(NOTIFICATION_SERVICE_SMS_ENABLED=True)
    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "language,expected_sent_message",
        [
            (
                "fi",
                (
                    "Muistathan ilmoittautumisesi tapahtumaan "
                    "Raija Malka & Kaija Saariaho: Blick. "
                    "04.01.2020 klo 02.00. "  # Timezone offset is +2 hours
                    "Test study group unit name. "
                    "Mikäli et pääse paikalle, peruutathan varauksesi sähköpostilla: "
                    "contact_email@example.org."
                ),
            ),
            (
                "en",
                (
                    "Please remember your enrolment for "
                    "Raija Malka & Kaija Saariaho: Blick. "
                    "04.01.2020 at 02.00. "  # Timezone offset is +2 hours
                    "Test study group unit name. "
                    "If you are unable to attend, please cancel your place by email: "
                    "contact_email@example.org."
                ),
            ),
            (
                "sv",
                (
                    "Kom ihåg din anmälan till evenemanget "
                    "Raija Malka & Kaija Saariaho: Blick. "  #
                    "04.01.2020 kl 02.00. "  # Timezone offset is +2 hours
                    "Test study group unit name. "
                    "Om du inte kan delta, vänligen avboka din bokning via e-post: "
                    "contact_email@example.org."
                ),
            ),
        ],
    )
    def test_send_upcoming_occurrence_sms_reminders_command_content(
        self,
        mocked_responses,
        mock_get_event_data,
        notification_sms_template_occurrence_upcoming_en,
        notification_sms_template_occurrence_upcoming_fi,
        notification_sms_template_occurrence_upcoming_sv,
        language: str,
        expected_sent_message: str,
    ):
        """
        Test send_upcoming_occurrence_sms_reminders command's sent SMS content
        """
        person = PersonFactory(
            name="Test person name",
            phone_number="123456789",
            language=language,
        )
        study_group = StudyGroupFactory(
            group_name="Test study group name",
            unit_name="Test study group unit name",
            person=person,
        )
        event = PalvelutarjotinEventFactory(
            contact_email="contact_email@example.org",
            contact_person=person,
        )
        occurrence = OccurrenceFactory(
            p_event=event,
            start_time=localtime(),
            end_time=localtime() + relativedelta(days=1),
        )
        EnrolmentFactory(
            occurrence=occurrence,
            notification_type=NOTIFICATION_TYPE_SMS,
            status=Enrolment.STATUS_APPROVED,
            study_group=study_group,
            person=person,
        )

        mocked_responses.add(
            responses.POST,
            url=notification_service.url,
            body="{}",
            status=200,
            content_type="application/json",
        )

        call_command("send_upcoming_occurrence_sms_reminders", days=0)

        assert len(mocked_responses.calls) == 1
        sent_body = json.loads(mocked_responses.calls[0].request.body)
        assert (len(sent_body["to"])) == 1
        assert sent_body["to"][0]["destination"] == person.phone_number
        assert sent_body["text"] == expected_sent_message

    @override_settings(NOTIFICATION_SERVICE_SMS_ENABLED=True)
    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "notification_type,expected_sms_count",
        [
            (NOTIFICATION_TYPE_SMS, 1),
            (NOTIFICATION_TYPE_EMAIL, 0),
            (NOTIFICATION_TYPE_ALL, 1),
        ],
    )
    def test_send_upcoming_occurrence_sms_reminders_no_consent_given(
        self,
        mocked_responses,
        mock_get_event_data,
        notification_sms_template_occurrence_upcoming_en,
        notification_sms_template_occurrence_upcoming_fi,
        notification_sms_template_occurrence_upcoming_sv,
        notification_type,
        expected_sms_count,
    ):
        person = PersonFactory(
            phone_number="123456789",
        )
        study_group = StudyGroupFactory(
            person=person,
        )
        event = PalvelutarjotinEventFactory(
            contact_email="contact_email@example.org",
            contact_person=person,
        )
        occurrence = OccurrenceFactory(
            p_event=event,
            start_time=localtime(),
            end_time=localtime() + relativedelta(days=1),
        )
        EnrolmentFactory(
            occurrence=occurrence,
            notification_type=notification_type,
            status=Enrolment.STATUS_APPROVED,
            study_group=study_group,
            person=person,
        )

        if expected_sms_count > 0:
            mocked_responses.add(
                responses.POST,
                url=notification_service.url,
                body="{}",
                status=200,
                content_type="application/json",
            )

        call_command("send_upcoming_occurrence_sms_reminders", days=0)
        assert len(mocked_responses.calls) == expected_sms_count


class TestCreateSampleEventsCommand:
    @staticmethod
    def _mock_linked_events(mocked_responses):
        mocked_responses.assert_all_requests_are_fired = False
        root = api_client.root
        created_events: dict[str, dict] = {}
        counter = 0

        mocked_responses.add(
            responses.GET,
            re.compile(rf"^{re.escape(root)}place/\?.*$"),
            json={
                "data": [
                    {
                        "id": "tprek:7259",
                        "@id": f"{root}place/tprek:7259/",
                    }
                ]
            },
            status=200,
        )
        mocked_responses.add(
            responses.GET,
            re.compile(rf"^{re.escape(root)}keyword_set/[^/]+/\?.*$"),
            json={
                "keywords": [
                    {"@id": f"{root}keyword/yso:p1235/"},
                ]
            },
            status=200,
        )

        def _handle_create(request):
            nonlocal counter
            counter += 1
            event_id = f"kultus:sample-{counter}"
            body = json.loads(request.body)
            body["id"] = event_id
            created_events[event_id] = body
            return (201, {"Content-Type": "application/json"}, json.dumps(body))

        def _handle_get(request):
            event_id = urlparse(request.url).path.rstrip("/").split("/")[-1]
            body = created_events[event_id]
            return (200, {"Content-Type": "application/json"}, json.dumps(body))

        def _handle_update(request):
            event_id = urlparse(request.url).path.rstrip("/").split("/")[-1]
            body = json.loads(request.body)
            created_events[event_id] = body
            return (200, {"Content-Type": "application/json"}, json.dumps(body))

        def _handle_delete(request):
            event_id = urlparse(request.url).path.rstrip("/").split("/")[-1]
            created_events.pop(event_id, None)
            return (204, {}, "")

        mocked_responses.add_callback(
            responses.POST,
            f"{root}event/",
            callback=_handle_create,
            content_type="application/json",
        )
        mocked_responses.add_callback(
            responses.GET,
            re.compile(rf"^{re.escape(root)}event/[^/]+/(?:\?.*)?$"),
            callback=_handle_get,
            content_type="application/json",
        )
        mocked_responses.add_callback(
            responses.PUT,
            re.compile(rf"^{re.escape(root)}event/[^/]+/$"),
            callback=_handle_update,
            content_type="application/json",
        )
        mocked_responses.add_callback(
            responses.DELETE,
            re.compile(rf"^{re.escape(root)}event/[^/]+/$"),
            callback=_handle_delete,
        )
        return created_events

    @pytest.mark.django_db
    @override_settings(DEBUG=True)
    def test_create_sample_events_basic_preset(self, mocked_responses):
        organisation = OrganisationFactory(publisher_id="ahjo:u4804001010")
        contact_person = PersonFactory(organisations=[organisation])
        created_le_events = self._mock_linked_events(mocked_responses)
        now = timezone.now()

        out = StringIO()
        call_command("create_sample_events", "--preset", "basic", stdout=out)

        assert PalvelutarjotinEvent.objects.count() == 4
        assert len(created_le_events) == 4

        p_events = list(PalvelutarjotinEvent.objects.order_by("id"))
        assert all(e.organisation_id == organisation.id for e in p_events)
        assert all(e.contact_person_id == contact_person.id for e in p_events)

        # All 4 LinkedEvents payloads have publisher & resolved place/keywords
        for le_event in created_le_events.values():
            assert le_event["publisher"] == organisation.publisher_id
            assert le_event["location"]["@id"].endswith("/place/tprek:7259/")
            assert le_event["keywords"]

        # 1. Unpublished event in past, 3 occurrences, no enrolments
        unpublished_past = p_events[0]
        assert created_le_events[unpublished_past.linked_event_id][
            "publication_status"
        ] == (PalvelutarjotinEvent.PUBLICATION_STATUS_DRAFT)
        past_occurrences = list(unpublished_past.occurrences.order_by("start_time"))
        assert len(past_occurrences) == 3
        assert all(occ.end_time < now for occ in past_occurrences)
        assert sum(occ.enrolments.count() for occ in past_occurrences) == 0

        # 2. Unpublished event in future, 3 occurrences, no enrolments
        unpublished_future = p_events[1]
        assert created_le_events[unpublished_future.linked_event_id][
            "publication_status"
        ] == (PalvelutarjotinEvent.PUBLICATION_STATUS_DRAFT)
        future_occurrences = list(unpublished_future.occurrences.order_by("start_time"))
        assert len(future_occurrences) == 3
        assert all(occ.start_time > now for occ in future_occurrences)
        assert sum(occ.enrolments.count() for occ in future_occurrences) == 0

        # 3. Published event with automatic approval
        auto_event = p_events[2]
        auto_le = created_le_events[auto_event.linked_event_id]
        assert (
            auto_le["publication_status"]
            == PalvelutarjotinEvent.PUBLICATION_STATUS_PUBLIC
        )
        assert auto_le["enrolment_start_time"] is not None
        assert auto_le["enrolment_end_time"] is not None
        assert auto_event.auto_acceptance is True
        assert auto_event.enrolment_start < now
        assert auto_event.has_space_for_enrolments() is True
        auto_occurrences = list(auto_event.occurrences.order_by("start_time"))
        assert len(auto_occurrences) == 3
        assert auto_occurrences[0].has_space_left() is False
        assert auto_occurrences[1].has_space_left() is True
        assert auto_occurrences[2].has_space_left() is True
        auto_enrolments = list(Enrolment.objects.filter(occurrence__p_event=auto_event))
        assert len(auto_enrolments) > 0
        assert all(e.status == Enrolment.STATUS_APPROVED for e in auto_enrolments)

        # 4. Published event with manual approval
        manual_event = p_events[3]
        manual_le = created_le_events[manual_event.linked_event_id]
        assert (
            manual_le["publication_status"]
            == PalvelutarjotinEvent.PUBLICATION_STATUS_PUBLIC
        )
        assert manual_le["enrolment_start_time"] is not None
        assert manual_le["enrolment_end_time"] is not None
        assert manual_event.auto_acceptance is False
        assert manual_event.enrolment_start < now
        assert manual_event.has_space_for_enrolments() is True
        manual_occurrences = list(manual_event.occurrences.order_by("start_time"))
        assert len(manual_occurrences) == 3
        assert manual_occurrences[0].has_space_left() is False
        assert manual_occurrences[1].has_space_left() is True
        assert manual_occurrences[2].has_space_left() is True
        manual_statuses = set(
            Enrolment.objects.filter(occurrence__p_event=manual_event).values_list(
                "status", flat=True
            )
        )
        assert manual_statuses == {Enrolment.STATUS_APPROVED, Enrolment.STATUS_PENDING}

    @pytest.mark.django_db
    @override_settings(DEBUG=True)
    def test_create_sample_events_single_event_and_prefix(self, mocked_responses):
        OrganisationFactory(publisher_id="ahjo:u4804001010")
        created_le_events = self._mock_linked_events(mocked_responses)

        call_command(
            "create_sample_events",
            "--events",
            "unpublished_past",
            "--prefix",
            "[Test]",
        )

        assert PalvelutarjotinEvent.objects.count() == 1
        le_event = next(iter(created_le_events.values()))
        assert le_event["name"]["fi"].startswith("[Test] ")
        assert le_event["name"]["en"].startswith("[Test] ")

    @pytest.mark.django_db
    @override_settings(DEBUG=False)
    def test_create_sample_events_list_works_without_debug(self, mocked_responses):
        out = StringIO()
        call_command("create_sample_events", "--list", stdout=out)

        output = out.getvalue()
        assert "basic" in output
        assert "unpublished_past" in output
        assert "published_manual_approval" in output
        assert len(mocked_responses.calls) == 0
        assert PalvelutarjotinEvent.objects.count() == 0

    @pytest.mark.django_db
    @override_settings(DEBUG=True)
    def test_create_sample_events_requires_selection_flag(self):
        with pytest.raises(CommandError, match="No events selected"):
            call_command("create_sample_events")

    @pytest.mark.django_db
    @override_settings(DEBUG=False)
    def test_create_sample_events_debug_guard_and_force(self, mocked_responses):
        OrganisationFactory(publisher_id="ahjo:u4804001010")
        self._mock_linked_events(mocked_responses)

        with pytest.raises(CommandError, match="DEBUG is False"):
            call_command("create_sample_events", "--events", "unpublished_past")

        call_command("create_sample_events", "--events", "unpublished_past", "--force")
        assert PalvelutarjotinEvent.objects.count() == 1

    @pytest.mark.django_db
    @override_settings(DEBUG=True)
    def test_create_sample_events_missing_organisation(self):
        with pytest.raises(CommandError, match="No Organisation found"):
            call_command("create_sample_events", "--events", "unpublished_past")

        with pytest.raises(CommandError, match="does not exist"):
            call_command(
                "create_sample_events",
                "--events",
                "unpublished_past",
                "--organisation-id",
                "999999",
            )

    @pytest.mark.django_db
    @override_settings(DEBUG=True)
    def test_create_sample_events_cleans_up_linked_event_on_db_error(
        self, mocked_responses
    ):
        OrganisationFactory(publisher_id="ahjo:u4804001010")
        created_le_events = self._mock_linked_events(mocked_responses)

        with (
            patch(
                "occurrences.management.commands.create_sample_events.OccurrenceFactory",
                side_effect=RuntimeError("DB failure"),
            ),
            pytest.raises(RuntimeError, match="DB failure"),
        ):
            call_command("create_sample_events", "--events", "unpublished_past")

        assert PalvelutarjotinEvent.objects.count() == 0
        assert len(created_le_events) == 0
