# Kultus (Palvelutarjotin) Backend Agent Instructions

## Role
You are working on `palvelutarjotin` (Kultus API), the Django/GraphQL backend that extends LinkedEvents with occurrences, study group enrolments, queues, organisations, and notifications, and owns the Kultus database.

## Ecosystem
- **`palvelutarjotin-ui`**: The public Teachers' UI for browsing activities and enrolling student groups.
- **`palvelutarjotin-admin`**: The Providers' UI for event providers and admins to manage events, occurrences, and enrolments.
- **`linkedevents`**: City of Helsinki centralized event API; Kultus API syncs event data with it via REST (`graphene_linked_events`, authenticated with `apikey` header via `LINKED_EVENTS_API_KEY` and `LINKED_EVENTS_DATA_SOURCE`).
- **External Dependencies**: Headless CMS (WordPress), Servicemap API (Helsinki schools/kindergartens), Unified Search (divisions), Notification Service API (SMS), Mailer (email), Keycloak / Helsinki Profile (OIDC auth), PowerBI (enrolment reports).
For the full architectural picture and local setup, see [Service architecture](README.md#service-architecture) and [Configuration](README.md#configuration) in the README.

## Commands
- **Install dependencies:** `uv sync --locked`. To add/update, edit `pyproject.toml` then run `uv lock`.
- **Run server:** `uv run manage.py runserver localhost:8081` (after `uv run manage.py migrate`).
- **Sample data:** `uv run manage.py create_sample_events --list` / `uv run manage.py create_sample_events --preset basic` (creates sample events in both LinkedEvents and Kultus DB; requires `DEBUG=True` or `--force`).
- **Containers:** This repo ships a `compose.yaml`. Use any Compose-compatible container engine (e.g., Podman Compose or Docker Compose). The README uses `docker compose up` as an example.
- **Test:** Run `uv run pytest`. Note: Tests require a PostgreSQL user with `CREATEDB` privileges (see the Database section in the README).
- **Lint & Format:** `pre-commit run -a ruff-check`, `pre-commit run -a ruff-format`.

## Architecture Map
Key top-level Django apps and packages:
- `occurrences`: Core domain models — `PalvelutarjotinEvent` (extends a LinkedEvents event via `linked_event_id`), `Occurrence`, `StudyGroup`, `StudyLevel`, `Enrolment`, `EventQueueEnrolment`, `VenueCustomData`, `Language`, plus GraphQL schema and enrolment notifications.
- `organisations`: Custom `User` model (`is_admin`, `is_staff`, `is_event_staff`), `Organisation` (provider/user), `OrganisationProposal`, and `Person` / `EnrolleePersonalData`.
- `graphene_linked_events`: REST client (`LinkedEventsApiClient`) and GraphQL types/queries/mutations proxying LinkedEvents.
- `servicemap`: GraphQL integration with Helsinki Servicemap API for schools, kindergartens, and colleges.
- `reports`: Enrolment reporting models (`EnrolmentReport`), JSON/CSV report and admin views for external consumers (e.g. PowerBI), and `sync_enrolment_reports` command.
- `gdpr`: Helsinki Profile GDPR data export and deletion API (`helsinki-profile-gdpr-api`).
- `verification_token`: Time-limited verification tokens (e.g. enrolment cancellation links).
- `notification_importers`: Management commands and admin tools for importing email/SMS `django-ilmoitin` notification templates from files or Google Sheets.
- `common`: Shared base models (`TimestampedModel`, `TranslatableModel`, `UUIDPrimaryKeyModel`), GraphQL mixins, and notification utilities.
- `utils`: Shared helpers and `add_admin_user` management command.
- `palvelutarjotin`: Project settings, root URLs, root GraphQL `schema.py`, OIDC/JWT auth backends (`oidc.py`), and `auditlog_settings.py`.

## Domain Logic
- **Events & LinkedEvents Split**: Event metadata (title, description, keywords, place, publisher) lives in LinkedEvents. `PalvelutarjotinEvent` links to it via `linked_event_id` and stores Kultus-specific fields (enrolment window, `needed_occurrences`, organisation, contact person, `occurrences`).
- **Occurrences, Study Groups & Enrolments**: Teachers enrol a `StudyGroup` into `Occurrence`s (`Enrolment`) or join a waitlist (`EventQueueEnrolment`). `needed_occurrences` controls how many occurrences a group enrols in together.
- **User Role Hierarchy**: Enforced in `organisations.models.User.save()`:
  - `is_admin=True` automatically implies `is_staff=True` (Django Admin access).
  - `is_staff=True` automatically implies `is_event_staff=True` (Providers' UI / event management access).
- **Visibility & Permission Rules**:
  - *Events (LinkedEvents):* Requests from `is_event_staff` users send the LinkedEvents `apikey` header (allowing access to draft/unpublished events and bypassing cache). Non-staff and anonymous users only see published events.
  - *Enrolments, Queued Enrolments & Study Groups:* Require `is_event_staff` (`@event_staff_member_required`) and are scoped to organisations the user's `Person` belongs to via `user_can_view` (`occurrences/schema.py`, `occurrences/models.py`). `StudyGroupNode` has narrow GraphQL path exceptions for enrolment and cancellation responses so teachers can read their own study group during those flows.
  - *Persons:* `PersonQuerySet.user_can_view` returns all persons for `is_event_staff` users, only the user's own `Person` for authenticated non-staff users, and none for anonymous users.
  - *Mutations:* Provider event/occurrence/enrolment mutations require `@event_staff_member_required` and organisation membership; `Organisation` CRUD mutations require `@superuser_required`; `myProfile` mutations require `@login_required`.
- **Data Retention & GDPR**: Personal data on `Person` and contact info on `PalvelutarjotinEvent` follow retention rules (`PERSONAL_DATA_RETENTION_PERIOD_MONTHS`, cleaned via `delete_retention_period_exceeding_contact_info`), and GDPR export/deletion is implemented via `GDPRModel` / `SerializableMixin`.
- **Enrolment Reports**: Maintained by `sync_enrolment_reports` (cronjob) and admin actions; avoid unnecessary LinkedEvents rehydration (`--ignore_linkedevents` when only enrolment status changed).

## Rules and Guardrails
- **Commits:** Must follow Conventional Commits, with max 72 characters for header and body lines (enforced by `commitlint` in `.pre-commit-config.yaml`).
- **Secrets:** Never read, print, or commit `.env` files or secrets.
- **Release Management:** Do not hand-edit `CHANGELOG.md`, `.release-please-manifest.json`, or the `version` in `pyproject.toml`. These are owned by `release-please`.
- **Migrations:** Do not edit existing database migrations. Always add new ones.
- **Snapshot Tests:** Snapshot tests (`syrupy`, `.ambr` files) should be updated deliberately, never blindly.
- **Supply Chain:** `uv.lock` uses `exclude-newer = "P3D"` in `pyproject.toml`. Do not remove it.
- **Django ORM:** Never read, mutate, or branch on Django's private `_prefetched_objects_cache`; rely on standard `.all()` calls with `prefetch_related` / `select_related` configured at the queryset/resolver level.
- **Code Style & Pre-commit Hooks:** No `print` statements (Ruff rule `T20`). Run Ruff check & format. Note `.pre-commit-config.yaml` also runs `md-toc` (for `README.md` TOC) and `shellcheck` on shell scripts.
- **Audit Logging:** Audit-logged models are configured in `palvelutarjotin/auditlog_settings.py`.
- **Destructive Operations:** Ask for confirmation before dropping/resetting the database, deleting volumes (e.g. `compose down -v`), or force-pushing.

## Cross-Repo Impact
Any changes to the GraphQL schema, LinkedEvents proxy fields, or OIDC/JWT authentication flow will affect `palvelutarjotin-ui` and `palvelutarjotin-admin`. Always name the consumer repos in the PR description if they are impacted.

*If a command or rule here no longer matches the repo, fix this file in the same change.*
