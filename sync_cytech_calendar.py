#!/usr/bin/env python3
"""Synchronise a CY Tech iCalendar/ICS feed into a dedicated Google Calendar."""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time as time_module
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from icalendar import Calendar
from bs4 import BeautifulSoup

SCOPES = ["https://www.googleapis.com/auth/calendar"]
TZ = ZoneInfo("Europe/Paris")
CALENDAR_NAME = "CY Tech — Emploi du temps"
MANAGED_BY = "cytech-ics-sync"


def as_datetime(value) -> datetime:
    """Convert an iCalendar date or datetime to an aware datetime."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=TZ) if value.tzinfo is None else value
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=TZ)
    raise ValueError(f"Type de date iCalendar non pris en charge : {type(value).__name__}")


def google_time(value) -> dict:
    if isinstance(value, date) and not isinstance(value, datetime):
        return {"date": value.isoformat()}
    dt = as_datetime(value)
    return {"dateTime": dt.isoformat(), "timeZone": str(dt.tzinfo)}


def event_identity(uid: str, start) -> str:
    # DTSTART disambiguates occurrences when an ICS repeats a UID.
    return f"{uid}|{as_datetime(start).isoformat()}"


CELCAT_BASE_URL = "https://celcat-calendar.cyu.fr"


def celcat_login(session: requests.Session, username: str, password: str) -> str:
    login_url = f"{CELCAT_BASE_URL}/LdapLogin"
    response = session.get(login_url, timeout=30)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    token_input = soup.find("input", {"name": "__RequestVerificationToken"})
    if not token_input or not token_input.get("value"):
        raise ValueError("CELCAT n'a pas fourni le jeton de connexion attendu.")
    response = session.post(
        f"{CELCAT_BASE_URL}/LdapLogin/Logon",
        data={
            "Name": username,
            "Password": password,
            "__RequestVerificationToken": token_input["value"],
        },
        headers={"Referer": login_url},
        timeout=30,
        allow_redirects=False,
    )
    if response.status_code not in (302, 303):
        raise ValueError(
            "Connexion CELCAT refusée ou format de connexion modifié. "
            "Vérifie les identifiants et l'authentification du portail."
        )
    redirect = urlparse(response.headers.get("Location", ""))
    federation_id = parse_qs(redirect.query).get("FederationIds", [None])[0]
    if not federation_id:
        raise ValueError("Connexion CELCAT effectuée, mais aucun identifiant de planning n'a été renvoyé.")
    return federation_id


def celcat_events(start_date: date, end_date: date) -> list[dict]:
    username = os.getenv("CELCAT_USERNAME")
    password = os.getenv("CELCAT_PASSWORD")
    if not username or not password:
        raise ValueError("Définis CELCAT_USERNAME et CELCAT_PASSWORD dans l'environnement.")
    session = requests.Session()
    federation_id = celcat_login(session, username, password)
    response = session.post(
        f"{CELCAT_BASE_URL}/Home/GetCalendarData",
        data={
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
            "resType": "104",
            "calView": "agendaWeek",
            "federationIds[]": [federation_id],
        },
        timeout=45,
    )
    response.raise_for_status()
    try:
        events = response.json()
    except requests.JSONDecodeError as error:
        raise ValueError("CELCAT n'a pas renvoyé de données JSON de planning.") from error
    if not isinstance(events, list):
        raise ValueError("Réponse planning CELCAT inattendue (liste d'événements attendue).")

    for event in events:
        detail = session.post(
            f"{CELCAT_BASE_URL}/Home/GetSideBarEvent",
            data={"eventId": event.get("id", "")},
            timeout=30,
        )
        detail.raise_for_status()
        event.update(detail.json())
    return events


def parse_celcat_events(raw_events: list[dict]) -> tuple[list[dict], datetime, datetime]:
    events = []
    starts = []
    ends = []
    for raw in raw_events:
        if raw.get("allDay"):
            continue
        start = datetime.fromisoformat(raw["start"]).replace(tzinfo=TZ)
        end = datetime.fromisoformat(raw["end"]).replace(tzinfo=TZ)
        elements = raw.get("elements", [])
        category = raw.get("eventCategory") or "Cours"
        subjects = []
        locations = []
        teachers = []
        notes = []
        for element in elements:
            label = element.get("label") or ""
            content = BeautifulSoup(element.get("content") or "", "html.parser").get_text(" ", strip=True)
            entity_type = element.get("entityType")
            if label == "Catégorie" and content:
                category = content
            elif label in ("Matière", "Name") and content:
                subjects.append(content)
            elif label == "Notes" and content:
                notes.append(content)
            elif entity_type == 102 and content:
                locations.append(content)
            elif entity_type == 101 and content:
                teachers.append(content)
        summary = category
        if subjects:
            summary += " — " + ", ".join(dict.fromkeys(subjects))
        description = "\n".join(dict.fromkeys(teachers + notes))
        identity = str(raw.get("id") or f"{start.isoformat()}|{summary}")
        event = {
            "summary": summary,
            "start": {"dateTime": start.isoformat(), "timeZone": str(TZ)},
            "end": {"dateTime": end.isoformat(), "timeZone": str(TZ)},
            "extendedProperties": {
                "private": {"cytech_sync": MANAGED_BY, "cytech_identity": identity}
            },
        }
        if locations:
            event["location"] = ", ".join(dict.fromkeys(locations))
        if description:
            event["description"] = description
        starts.append(start)
        ends.append(end)
        events.append((identity, event))
    if not events:
        raise ValueError("Aucun cours CELCAT trouvé dans la période ; rien n'a été modifié par sécurité.")
    return events, min(starts), max(ends)


def load_celcat(start_date: date, end_date: date) -> tuple[list[dict], datetime, datetime]:
    return parse_celcat_events(celcat_events(start_date, end_date))


def load_ics(url: str) -> tuple[list[dict], datetime, datetime]:
    response = requests.get(url, timeout=45)
    response.raise_for_status()
    calendar = Calendar.from_ical(response.content)
    events = []
    starts = []
    ends = []

    for component in calendar.walk("VEVENT"):
        if str(component.get("STATUS", "")).upper() == "CANCELLED":
            continue
        uid = str(component.get("UID", "")).strip()
        start = component.get("DTSTART")
        end = component.get("DTEND")
        if not uid or start is None or end is None:
            continue
        if component.get("RRULE"):
            raise ValueError(
                "Le flux contient un événement RRULE (récurrent non développé). "
                "L'export ADE devrait fournir les séances une par une ; vérifiez "
                "le format de l'export avant de synchroniser."
            )

        start_value, end_value = start.dt, end.dt
        identity = event_identity(uid, start_value)
        starts.append(as_datetime(start_value))
        ends.append(as_datetime(end_value))
        event = {
            "summary": str(component.get("SUMMARY", "Cours CY Tech")),
            "start": google_time(start_value),
            "end": google_time(end_value),
            "extendedProperties": {
                "private": {"cytech_sync": MANAGED_BY, "cytech_identity": identity}
            },
        }
        for source, target in (("LOCATION", "location"), ("DESCRIPTION", "description")):
            value = component.get(source)
            if value:
                event[target] = str(value)
        events.append((identity, event))

    if not events:
        raise ValueError(
            "Aucun cours trouvé dans le flux ICS. Par sécurité, rien n'a été modifié. "
            "Vérifiez l'URL et la période choisie dans ADE."
        )
    if len({identity for identity, _ in events}) != len(events):
        raise ValueError("Le flux contient des séances dupliquées (UID + date de début identiques).")
    return events, min(starts), max(ends)


def get_credentials() -> Credentials:
    token_file = Path(os.getenv("GOOGLE_TOKEN_FILE", "token.json"))
    credentials_file = Path(os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json"))
    creds = None
    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not credentials_file.exists():
                raise FileNotFoundError(
                    f"Fichier OAuth absent : {credentials_file}. "
                    "Téléchargez les identifiants OAuth Desktop depuis Google Cloud."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_file), SCOPES)
            creds = flow.run_local_server(port=0)
        token_file.write_text(creds.to_json(), encoding="utf-8")
    return creds


def execute_with_retry(request, attempts: int = 6):
    """Retry Google API transient errors with exponential backoff and jitter."""
    for attempt in range(attempts):
        try:
            return request.execute()
        except HttpError as error:
            status = getattr(error.resp, "status", None)
            reason = ""
            try:
                payload = json.loads(error.content.decode("utf-8"))
                errors = payload.get("error", {}).get("errors", [])
                reason = errors[0].get("reason", "") if errors else ""
            except (AttributeError, UnicodeDecodeError, json.JSONDecodeError):
                pass
            if status not in (429, 500, 503) and reason not in {
                "rateLimitExceeded", "userRateLimitExceeded", "backendError"
            }:
                raise
            if attempt == attempts - 1:
                raise
            delay = min(2 ** attempt, 60) + random.random()
            print(f"Google limite temporairement les requêtes ; nouvelle tentative dans {delay:.1f}s…")
            time_module.sleep(delay)


def execute_mutations(service, calendar_id: str, operations: list[tuple[str, dict]]) -> None:
    """Apply writes serially to avoid bursting the Google Calendar API quota."""
    for index, (action, body) in enumerate(operations):
        if action == "insert":
            request = service.events().insert(calendarId=calendar_id, body=body)
        elif action == "update":
            request = service.events().update(
                calendarId=calendar_id, eventId=body["id"], body=body["event"]
            )
        else:
            request = service.events().delete(calendarId=calendar_id, eventId=body["id"])
        execute_with_retry(request)
        if index < len(operations) - 1:
            time_module.sleep(1.0)


def ensure_calendar(service, dry_run: bool) -> str:
    page_token = None
    while True:
        result = execute_with_retry(service.calendarList().list(pageToken=page_token))
        for calendar in result.get("items", []):
            if calendar.get("summary") == CALENDAR_NAME:
                return calendar["id"]
        page_token = result.get("nextPageToken")
        if not page_token:
            break
    if dry_run:
        print(f"[simulation] Création du calendrier « {CALENDAR_NAME} »")
        return "__dry_run__"
    result = service.calendars().insert(body={"summary": CALENDAR_NAME}).execute()
    return result["id"]


def list_managed_events(service, calendar_id: str) -> dict[str, dict]:
    result_by_identity = {}
    page_token = None
    while True:
        result = execute_with_retry(service.events().list(
            calendarId=calendar_id,
            maxResults=2500,
            pageToken=page_token,
            showDeleted=False,
        ))
        for event in result.get("items", []):
            private = event.get("extendedProperties", {}).get("private", {})
            if private.get("cytech_sync") == MANAGED_BY and private.get("cytech_identity"):
                result_by_identity[private["cytech_identity"]] = event
        page_token = result.get("nextPageToken")
        if not page_token:
            return result_by_identity


def sync(source: str, dry_run: bool, start_date: date, end_date: date) -> None:
    if source == "celcat":
        source_events, range_start, range_end = load_celcat(start_date, end_date)
    else:
        source_events, range_start, range_end = load_ics(source)
    print(f"Planning lu : {len(source_events)} cours, du {range_start:%d/%m/%Y} au {range_end:%d/%m/%Y}.")
    service = build("calendar", "v3", credentials=get_credentials())
    calendar_id = ensure_calendar(service, dry_run)
    if dry_run and calendar_id == "__dry_run__":
        existing = {}
    else:
        existing = list_managed_events(service, calendar_id)

    incoming = {identity: event for identity, event in source_events}
    updated = created = deleted = 0
    stale = set(existing) - set(incoming)
    operations: list[tuple[str, dict]] = []

    # Only prune missing events within the date range represented by the source.
    # This avoids deleting older/future courses if the requested range changes.
    for identity in stale:
        old = existing[identity]
        start = old.get("start", {})
        start_text = start.get("dateTime", start.get("date"))
        if not start_text:
            continue
        old_start = datetime.fromisoformat(start_text)
        if old_start.tzinfo is None:
            old_start = old_start.replace(tzinfo=TZ)
        if range_start <= old_start <= range_end:
            deleted += 1
            print(f"- Suppression : {old.get('summary', '(sans titre)')}")
            operations.append(("delete", {"id": old["id"]}))

    for identity, event in incoming.items():
        if identity in existing:
            old = existing[identity]
            # Avoid a write when the calendar-relevant fields have not changed.
            comparable = ("summary", "location", "description", "start", "end")
            if all(old.get(key) == event.get(key) for key in comparable):
                continue
            updated += 1
            print(f"~ Mise à jour : {event['summary']}")
            operations.append(("update", {"id": old["id"], "event": event}))
        else:
            created += 1
            print(f"+ Ajout : {event['summary']}")
            operations.append(("insert", event))

    if not dry_run and operations:
        execute_mutations(service, calendar_id, operations)

    print(f"Terminé : {created} ajout(s), {updated} mise(s) à jour, {deleted} suppression(s).")
    if dry_run:
        print("Simulation uniquement. Relancez avec --apply pour écrire dans Google Agenda.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Appliquer les modifications (par défaut : simulation).")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ics-url", help="URL privée d'un flux iCalendar.")
    source.add_argument("--celcat", action="store_true", help="Récupérer le planning directement depuis CELCAT CYU.")
    parser.add_argument("--from", dest="start_date", type=date.fromisoformat, default=date.today() - timedelta(days=30), help="Début inclus (AAAA-MM-JJ), défaut : il y a 30 jours.")
    parser.add_argument("--to", dest="end_date", type=date.fromisoformat, default=date.today() + timedelta(days=120), help="Fin (AAAA-MM-JJ), défaut : dans 120 jours.")
    args = parser.parse_args()
    selected_source = "celcat" if args.celcat else (args.ics_url or os.getenv("CYTECH_ICAL_URL"))
    if not selected_source:
        parser.error("Indiquez --ics-url / CYTECH_ICAL_URL ou utilisez --celcat.")
    if args.end_date <= args.start_date:
        parser.error("--to doit être postérieur à --from.")
    try:
        sync(selected_source, dry_run=not args.apply, start_date=args.start_date, end_date=args.end_date)
    except (requests.RequestException, HttpError, ValueError, FileNotFoundError) as error:
        print(f"Erreur : {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
