#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Webhook Discord — Info trafic BUS via l'API PRIM d'Île-de-France Mobilités.

Poll l'endpoint bulk des perturbations PRIM, filtre les lignes de bus
précises configurées, et envoie sur Discord uniquement les perturbations
nouvelles ou mises à jour (anti-doublon via un fichier d'état local).

Bibliothèque standard uniquement : aucune dépendance à installer
(à part Python >= 3.10, et tzdata sous Windows si tu veux les fuseaux
parfaits dans les horaires des messages).

Configuration : voir .env.example (copie-le en .env et remplis-le).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

# Endpoint officiel « Messages Info Trafic — Requête globale » (bulk).
# Vérifié : sans clé valide -> 401 {"message":"Unauthorized"}.
PRIM_DISRUPTIONS_URL = (
    "https://prim.iledefrance-mobilites.fr/marketplace/disruptions_bulk/disruptions/v2"
)

DISCORD_MAX_EMBEDS_PER_MESSAGE = 10
DISCORD_MAX_TITLE = 256
DISCORD_MAX_DESCRIPTION = 4096
DISCORD_MAX_FIELD_VALUE = 1024
STATE_TTL_DAYS = 30  # purge des empreintes vues il y a plus de 30 jours


# --------------------------------------------------------------------------
# .env
# --------------------------------------------------------------------------
def load_env(path: Path) -> None:
    """Charge un fichier .env sans écraser les variables déjà définies."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass
class Config:
    prim_api_key: str
    discord_webhook_url: str
    bus_lines: list[str]  # numéros affichés (ex. ["114", "75"]) ou IDs complets
    poll_interval: int = 300
    send_initial: bool = True
    use_line_emojis: bool = True  # badges :70: (emojis custom du serveur Discord)
    state_file: Path = field(default_factory=lambda: Path(__file__).with_name("etat.json"))

    @classmethod
    def from_env(
        cls, lines_override: str | None = None, allow_missing_webhook: bool = False
    ) -> "Config":
        load_env(Path(__file__).with_name(".env"))

        api_key = os.environ.get("PRIM_API_KEY", "").strip()
        webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        lines_raw = lines_override if lines_override is not None else os.environ.get("BUS_LINES", "")
        bus_lines = [s.strip() for s in lines_raw.split(",") if s.strip()]

        errors: list[str] = []
        if not api_key or api_key == "COLLE_TA_CLE_API_PRIM_ICI":
            errors.append(
                "PRIM_API_KEY manquante. Crée un compte sur "
                "https://prim.iledefrance-mobilites.fr puis génère un token : "
                "menu personnel -> « Mes jetons d'authentification » -> API -> « Générer mon token »."
            )
        if not webhook or "COLLE_TON_URL_WEBHOOK_ICI" in webhook:
            if not allow_missing_webhook:  # --dry-run n'envoie rien sur Discord
                errors.append(
                    "DISCORD_WEBHOOK_URL manquante. Discord : Paramètres du serveur -> "
                    "Intégrations -> Webhooks -> Nouveau webhook -> Copier l'URL du webhook."
                )
        elif "discord.com/api/webhooks/" not in webhook and "discordapp.com/api/webhooks/" not in webhook:
            errors.append("DISCORD_WEBHOOK_URL ne ressemble pas à une URL de webhook Discord.")
        if not bus_lines:
            errors.append(
                "BUS_LINES vide. Mets les numéros de bus affichés sur le véhicule, "
                "séparés par des virgules, ex. BUS_LINES=114,75,91"
            )
        if errors:
            raise SystemExit("Configuration incomplète :\n- " + "\n- ".join(errors))

        try:
            poll = int(os.environ.get("POLL_INTERVAL_SECONDS", "300"))
        except ValueError:
            poll = 300
        if poll < 60:
            poll = 60
        if poll < 120:
            print(
                f"[attention] POLL_INTERVAL_SECONDS={poll} : le quota PRIM par défaut "
                "est de 1000 requêtes/jour par API. 5 min (300 s) = 288/jour, recommandé.",
                file=sys.stderr,
            )

        send_initial = os.environ.get("SEND_INITIAL", "true").strip().lower() not in ("0", "false", "non", "no")
        # LINE_EMOJIS=false si ton serveur Discord n'a pas d'emojis custom
        # nommés 169, 70, PC1… (sinon Discord affiche ":70:" en toutes lettres).
        use_line_emojis = os.environ.get("LINE_EMOJIS", "true").strip().lower() not in (
            "0", "false", "non", "no",
        )
        return cls(
            prim_api_key=api_key,
            discord_webhook_url=webhook,
            bus_lines=bus_lines,
            poll_interval=poll,
            send_initial=send_initial,
            use_line_emojis=use_line_emojis,
        )


# --------------------------------------------------------------------------
# API PRIM
# --------------------------------------------------------------------------
def fetch_disruptions(api_key: str, timeout: int = 30) -> dict:
    """GET bulk disruptions. Lève RuntimeError avec un message actionnable."""
    req = urllib.request.Request(
        PRIM_DISRUPTIONS_URL,
        headers={"apiKey": api_key, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        if e.code in (401, 403):
            raise RuntimeError(
                f"PRIM refuse la clé API (HTTP {e.code}). Vérifie PRIM_API_KEY "
                f"(token généré dans « Mes jetons d'authentification » -> API). Réponse: {body}"
            ) from e
        if e.code == 429:
            raise RuntimeError(
                "PRIM : quota dépassé (429). Par défaut 1000 requêtes/jour/API : "
                "augmente POLL_INTERVAL_SECONDS (300 = 288/jour)."
            ) from e
        raise RuntimeError(f"PRIM HTTP {e.code}: {body}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"PRIM injoignable: {e.reason}") from e


def parse_prim_date(value: str | None) -> datetime | None:
    """'20250113T180000' (heure de Paris) -> datetime aware si tzdata présent."""
    if not value:
        return None
    raw = value.strip()
    try:
        naive = datetime.strptime(raw, "%Y%m%dT%H%M%S")
    except ValueError:
        # Format ISO UTC du bulk (lastUpdatedDate), ex. 2026-12-15T20:14:15.745Z
        try:
            return datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
        except ValueError:
            return None
    try:
        from zoneinfo import ZoneInfo

        return naive.replace(tzinfo=ZoneInfo("Europe/Paris"))
    except Exception:  # Windows sans tzdata : on garde l'heure locale telle quelle
        return naive


def format_prim_date(value: str | None) -> str:
    dt = parse_prim_date(value)
    return dt.strftime("%d/%m/%Y %H:%M") if dt else (value or "?")


# --------------------------------------------------------------------------
# Filtrage bus précis + jointure lignes/perturbations
# --------------------------------------------------------------------------
@dataclass
class RelevantDisruption:
    disruption: dict
    line_labels: list[str]  # numéros de bus concernés, ex. ["114"]
    impacted_stop_names: list[str]
    fingerprint: str


def disruption_fingerprint(d: dict) -> str:
    """Change quand la perturbation est créée ou mise à jour côté PRIM."""
    return f"{d.get('id')}|{d.get('lastUpdate')}|{d.get('title')}"


# Familles de lignes : libellé court configuré -> shortNames PRIM réels.
LINE_FAMILY_ALIASES: dict[str, set[str]] = {
    "pc": {"pc1", "pc2", "pc3"},
}


def _normalize(s: str) -> str:
    return re.sub(r"\s+", "", str(s)).casefold()


def select_relevant(payload: dict, bus_lines: list[str]) -> list[RelevantDisruption]:
    """
   payload bulk PRIM :
      disruptions[]: {id, applicationPeriods[{begin,end}], lastUpdate,
                      cause, severity, tags, title, message (HTML), shortMessage}
      lines[]: {id, name, shortName, mode, networkId,
                impactedObjects[{type, id, name, disruptionIds[]}]}
    """
    disruptions_by_id = {d.get("id"): d for d in payload.get("disruptions", []) if d.get("id")}

    wanted_short: set[str] = set()
    for x in bus_lines:
        if ":" in x:
            continue
        wanted_short.add(_normalize(x))
        # "PC" seul ne correspond à rien dans PRIM : les circulaires
        # parisiennes s'appellent PC1, PC2, PC3. On étend la famille.
        wanted_short.update(LINE_FAMILY_ALIASES.get(_normalize(x), set()))
    wanted_ids = {x.strip() for x in bus_lines if ":" in x}  # ex. line:IDFM:C0xxxxx

    found: dict[str, RelevantDisruption] = {}
    for line in payload.get("lines", []) or []:
        if _normalize(line.get("mode", "")) != "bus":
            continue
        short_name = str(line.get("shortName") or line.get("name") or "").strip()
        if _normalize(short_name) not in wanted_short and line.get("id") not in wanted_ids:
            continue

        for obj in line.get("impactedObjects", []) or []:
            for did in obj.get("disruptionIds", []) or []:
                disruption = disruptions_by_id.get(did)
                if disruption is None:
                    continue
                entry = found.get(did)
                if entry is None:
                    entry = RelevantDisruption(
                        disruption=disruption,
                        line_labels=[],
                        impacted_stop_names=[],
                        fingerprint=disruption_fingerprint(disruption),
                    )
                    found[did] = entry
                label = short_name or str(line.get("id"))
                if label not in entry.line_labels:
                    entry.line_labels.append(label)
                if obj.get("type") in ("stop_point", "stop_area") and obj.get("name"):
                    if obj["name"] not in entry.impacted_stop_names:
                        entry.impacted_stop_names.append(obj["name"])

    def severity_rank(item: RelevantDisruption) -> int:
        sev = str(item.disruption.get("severity", "")).upper()
        if "BLOQU" in sev or "BLOCK" in sev:
            return 0
        if "PERTURB" in sev or "DISTURB" in sev:
            return 1
        return 2

    return sorted(found.values(), key=severity_rank)


# --------------------------------------------------------------------------
# Discord
# --------------------------------------------------------------------------
class _MLStripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []

    def handle_data(self, data: str) -> None:
        self._chunks.append(data)

    def get_text(self) -> str:
        return "".join(self._chunks)


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    parser = _MLStripper()
    try:
        parser.feed(text)
        stripped = parser.get_text()
    except Exception:
        stripped = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(stripped)).strip()


def truncate(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


CAUSE_STYLES = {
    "PERTURBATION": ("⚠️", "Perturbation"),
    "DISTURBANCE": ("⚠️", "Perturbation"),
    "TRAVAUX": ("🚧", "Travaux"),
    "WORKS": ("🚧", "Travaux"),
    "INFORMATION": ("ℹ️", "Information"),
}

def cause_style(cause: str) -> tuple[str, str]:
    return CAUSE_STYLES.get((cause or "").upper(), ("🚌", cause or "Information"))


# Noms FR codés en dur : pas de dépendance à la locale du système.
WEEKDAYS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS_FR = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]


def format_date_fr(value: str | None) -> str:
    """'20250113T180000' -> 'lundi 13 janvier 2025 à 18:00' (heure omise à minuit)."""
    dt = parse_prim_date(value)
    if dt is None:
        return value or "?"
    text = f"{WEEKDAYS_FR[dt.weekday()]} {dt.day} {MONTHS_FR[dt.month - 1]} {dt.year}"
    if dt.hour or dt.minute:
        text += f" à {dt.hour:02d}:{dt.minute:02d}"
    return text


def format_periods(periods: list[dict]) -> str:
    if not periods:
        return "Période non précisée"
    ranges = [f"Du {format_date_fr(p.get('begin'))} au {format_date_fr(p.get('end'))}" for p in periods]
    return ranges[0] if len(ranges) == 1 else "\n".join(f"• {r}" for r in ranges)


def severity_style(severity: str) -> tuple[str, str, int]:
    """(icône, libellé passager, couleur d'embed) selon la gravité PRIM."""
    sev = (severity or "").upper()
    if "BLOQU" in sev or "BLOCK" in sev:
        return "🔴", "Bloquant", 0xE74C3C
    if "PERTURB" in sev or "DISTURB" in sev:
        return "🟠", "Perturbé", 0xE67E22
    return "🔵", "Information", 0x3498DB


# Emojis custom du serveur FINAL (Rive Gauche, guild 1371045076796702870),
# relevés via l'API bot. Un message webhook/API ne rend PAS les shortcodes
# tapés au clavier (':70:' reste littéral) : il faut la syntaxe complète
# '<:70:ID_EMOJI>'. Si un emoji est recréé côté serveur, son ID change :
# mettre à jour ce mapping. Lignes sans emoji ici -> repli en gras.
LINE_EMOJI_IDS = {
    "30": "1567644535276830920",
    "70": "1567644651819765952",
    "82": "1567644672665325678",
    "169": "1567644726486761493",
    "171": "1567644754735534232",
    "260": "1567644902664437821",
    "PC": "1567644698603032597",
}


def emoji_badge(label: str, use_line_emojis: bool = True) -> str | None:
    """
    Badge emoji d'une ligne, ou None si aucun emoji connu.
    PC1/PC2/PC3 -> l'emoji ':PC:' du serveur (demandé par l'utilisateur).
    """
    if not use_line_emojis:
        return None
    clean = re.sub(r"[^A-Za-z0-9_]", "_", str(label).strip())
    emoji_id = LINE_EMOJI_IDS.get(clean)
    if emoji_id:
        return f"<:{clean}:{emoji_id}>"
    if clean.upper().startswith("PC") and "PC" in LINE_EMOJI_IDS:
        return f"<:PC:{LINE_EMOJI_IDS['PC']}>"
    return None


def line_badges(
    labels: list[str], use_line_emojis: bool = True, separator: str = " "
) -> str:
    """
    Badges de ligne pour messages API : '<:70:ID>' si l'emoji existe sur le
    serveur final, sinon numéro en gras (jamais de ':70:' littéral illisible).
    """
    if not labels:
        return "?"
    parts = [emoji_badge(label, use_line_emojis) or f"**{label}**" for label in labels]
    return separator.join(parts)


def replace_line_mentions(text: str, labels: list[str], use_line_emojis: bool = True) -> str:
    """
    Dans le détail PRIM, remplace les mentions 'ligne 70' / 'bus PC2' par
    l'emoji de la ligne (uniquement si l'emoji existe). Le contexte
    'ligne/bus' est exigé : un '30' de date ('30 novembre') n'est pas touché.
    """
    if not use_line_emojis or not text:
        return text
    mapping: dict[str, str] = {}
    for label in labels:
        badge = emoji_badge(label, True)
        if badge:
            mapping[str(label).casefold()] = badge
            if str(label).upper().startswith("PC"):
                mapping.setdefault("pc", emoji_badge("PC", True))
    if not mapping:
        return text
    tokens = sorted(mapping, key=len, reverse=True)
    pattern = re.compile(
        r"(?i)\b(lignes?|bus)(\s+)(" + "|".join(re.escape(t) for t in tokens) + r")(?![A-Za-z0-9])"
    )
    return pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{mapping[m.group(3).casefold()]}", text)


DETAIL_LABELS = ("Reprise estimée", "Quand", "Raison")


def format_body_details(body: str) -> str:
    """
    Rend le détail PRIM plus lisible : 'Reprise estimée', 'Quand' et 'Raison'
    deviennent des paragraphes séparés, et leur valeur (date/heure, motif)
    est mise en gras. Ex. :
        '… 03h00. Raison : travaux.' ->
        '… 03h00.\\n\\nReprise estimée : **…03h00**.\\n\\nRaison : **travaux**.'
    """
    if not body:
        return body
    text = body
    for label in DETAIL_LABELS:
        text = re.sub(rf"(?<!\n)\s*({re.escape(label)}\s*:)", r"\n\n\1", text, flags=re.IGNORECASE)
    for label in DETAIL_LABELS:
        pattern = re.compile(rf"({re.escape(label)}\s*:\s*)([^.\n]+)", re.IGNORECASE)

        def _bold(m: re.Match) -> str:
            return f"{m.group(1)}**{m.group(2).strip()}**"

        text = pattern.sub(_bold, text)
    return text.strip()


def bold_stop_names(text: str, stop_names: list[str]) -> str:
    """Met en gras les noms d'arrêts impactés cités dans le détail PRIM."""
    names = sorted({n for n in stop_names if n}, key=len, reverse=True)
    if not text or not names:
        return text
    pattern = re.compile("|".join(re.escape(n) for n in names))
    return pattern.sub(lambda m: f"**{m.group(0)}**", text)


def join_fr(items: list[str]) -> str:
    """['a'] -> 'a' ; ['a','b'] -> 'a et b' ; ['a','b','c'] -> 'a, b et c'."""
    if len(items) <= 1:
        return items[0] if items else ""
    if len(items) == 2:
        return f"{items[0]} et {items[1]}"
    return ", ".join(items[:-1]) + f" et {items[-1]}"


# En-tête du format d'origine, par cause (shortcodes Discord standard).
HEADER_PREFIXES = {
    "TRAVAUX": ":construction: ⚠:oncoming_bus:",
    "WORKS": ":construction: ⚠:oncoming_bus:",
    "PERTURBATION": "⚠:oncoming_bus:",
    "DISTURBANCE": "⚠:oncoming_bus:",
    "INFORMATION": ":information_source: :oncoming_bus:",
}

CLOSING_LINE = "Veuillez nous excuser pour la gêne occasionnée."


def build_embed(item: RelevantDisruption, use_line_emojis: bool = True) -> dict:
    """
    Embed au format des annonces d'origine, sans source ni champs techniques :
      Titre       : « 🚌 Ligne 70 — 🚧 Travaux » (Unicode : les ':70:' littéraux
                    ne se rendent pas dans un titre Discord)
      Description : ':construction: ⚠:oncoming_bus: Lignes :70: - Du … au …'
                    <détail PRIM nettoyé>
                    ':x: Les arrêts … ne seront pas desservis.'
                    'Veuillez nous excuser pour la gêne occasionnée.'
                    'Lignes concernées\\n:70:'
    La couleur de l'embed garde la gravité (rouge/orange/bleu).
    Le « report aux arrêts » n'est pas inventé : quand PRIM le donne, il
    est dans le détail texte ci-dessus.
    """
    d = item.disruption
    cause_raw = str(d.get("cause", "")).upper()
    cause_icon, cause_label = cause_style(str(d.get("cause", "")))
    _sev_icon, _sev_label, sev_color = severity_style(str(d.get("severity", "")))
    labels = item.line_labels or ["?"]
    badges = line_badges(labels, use_line_emojis)
    badges_csv = line_badges(labels, use_line_emojis, separator=", ")
    periods = d.get("applicationPeriods") or []

    noun = "Lignes" if len(labels) > 1 else "Ligne"
    # Titre en emoji Unicode uniquement : les shortcodes ':70:' ne se rendent
    # PAS dans un titre d'embed (texte littéral), alors qu'ils marchent
    # dans la description (en-tête + bloc final ci-dessous).
    title = truncate(
        f"🚌 {noun} {', '.join(labels)} — {cause_icon} {cause_label}",
        DISCORD_MAX_TITLE,
    )

    # --- Description au format d'origine ---------------------------------
    prefix = HEADER_PREFIXES.get(cause_raw, ":oncoming_bus:")
    if periods:
        ranges = [
            f"Du {format_date_fr(p.get('begin'))} au {format_date_fr(p.get('end'))}"
            for p in periods
        ]
        header_line = f"{prefix} Lignes {badges_csv} - {' ; '.join(ranges)}"
    else:
        header_line = f"{prefix} Lignes {badges_csv}"

    body = strip_html(d.get("message") or d.get("shortMessage") or d.get("title") or "")
    # Mentions de lignes -> emoji de la ligne ; noms d'arrêts -> gras
    body = replace_line_mentions(body, labels, use_line_emojis)
    body = bold_stop_names(body, item.impacted_stop_names)
    body = format_body_details(body)

    stops_line = ""
    if item.impacted_stop_names:
        # Tri alphabétique : l'ordre PRIM est instable d'un appel à l'autre.
        stops_sorted = sorted(set(item.impacted_stop_names), key=str.casefold)
        shown = [f"**{name}**" for name in stops_sorted[:10]]
        stops_text = join_fr(shown)
        if len(stops_sorted) > 10:
            stops_text += f" (+{len(stops_sorted) - 10} autres)"
        stops_line = f":x: Les arrêts {stops_text} ne seront pas desservis."

    footer_block = f"Lignes concernées\n{badges}"

    def assemble(body_text: str) -> str:
        parts = [header_line]
        if body_text:
            parts.append(body_text)
        if stops_line:
            parts.append(stops_line)
        parts.append(CLOSING_LINE)
        parts.append(footer_block)
        return "\n\n".join(parts)

    description = assemble(body)
    if len(description) > DISCORD_MAX_DESCRIPTION:
        # On tronque le détail PRIM, jamais l'en-tête ni le bloc final.
        overhead = len(description) - len(body)
        budget = DISCORD_MAX_DESCRIPTION - overhead - 1  # -1 pour le « … »
        body = body[: max(budget, 0)].rstrip() + "…"
        description = assemble(body)
    description = truncate(description, DISCORD_MAX_DESCRIPTION)

    embed: dict = {
        "title": title,
        "description": description,
        "color": sev_color,
    }
    return embed


def _paris_wall_now() -> datetime:
    """Maintenant en heure murale de Paris, sans tzinfo (comparaison homogène)."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Europe/Paris")).replace(tzinfo=None)
    except Exception:  # Windows sans tzdata : heure locale de la machine
        return datetime.now()


def format_relative_fr(value: str | None, now_wall: datetime | None = None) -> str:
    """'20250113T172013' -> 'à l'instant', 'il y a 5 min', 'il y a 2 h 15', 'il y a 3 j'."""
    dt = parse_prim_date(value)
    if dt is None:
        return "?"
    if dt.tzinfo is not None:
        # Horodatage UTC (ISO) -> heure murale de Paris pour comparer avec now_wall
        try:
            from zoneinfo import ZoneInfo

            dt_wall = dt.astimezone(ZoneInfo("Europe/Paris")).replace(tzinfo=None)
        except Exception:
            dt_wall = dt.astimezone().replace(tzinfo=None)  # fuseau local de la machine
    else:
        dt_wall = dt.replace(tzinfo=None)
    seconds = int(((now_wall or _paris_wall_now()) - dt_wall).total_seconds())
    if seconds < 60:
        return "à l'instant"
    if seconds < 3600:
        return f"il y a {seconds // 60} min"
    if seconds < 86400:
        hours, minutes = divmod(seconds // 60, 60)
        return f"il y a {hours} h {minutes:02d}" if minutes else f"il y a {hours} h"
    return f"il y a {seconds // 86400} j"


def build_summary_embed(last_update: str | None) -> dict:
    """
    Dernier embed de la vague : les autres lignes circulent normalement,
    avec en petit (footer) la dernière actualisation PRIM en relatif.
    """
    updated = parse_prim_date(last_update)
    if updated is not None and updated.tzinfo is not None:
        timestamp = updated.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    elif updated is not None:
        timestamp = updated.strftime("%Y-%m-%dT%H:%M:%S")
    else:
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "description": ":white_check_mark: **Les autres lignes de bus de Rives Gauche circulent normalement**",
        "color": 0x2ECC71,  # vert
        "footer": {"text": f"Dernière actualisation : {format_relative_fr(last_update)}"},
        "timestamp": timestamp,
    }


def preview_embed(embed: dict) -> str:
    """Rendu texte lisible d'un embed, pour le --dry-run dans le terminal."""
    lines = [f"Titre : {embed.get('title', '')}"]
    if embed.get("description"):
        lines.append(embed["description"])
    for f in embed.get("fields", []):
        lines.append(f"{f['name']} : {f['value']}")
    if embed.get("footer", {}).get("text"):
        lines.append(embed["footer"]["text"])
    return "\n".join(lines)


def _discord_headers() -> dict:
    # Sans UA explicite, Discord/Cloudflare bloque le "Python-urllib"
    # par défaut (HTTP 403, error code 1010).
    return {"User-Agent": "IDFM-Bus-Webhook/1.0 (Python-urllib; webhook info trafic)"}


def _embeds_payload(embeds: list[dict]) -> dict:
    # Volontairement AUCUN "username" : on garde le nom (et l'avatar)
    # configurés sur le webhook Discord lui-même, tels que mis par l'admin.
    return {"embeds": embeds}


def _embed_size(embed: dict) -> int:
    size = len(embed.get("title", "")) + len(embed.get("description", ""))
    size += len((embed.get("footer") or {}).get("text", ""))
    for f in embed.get("fields", []) or []:
        size += len(f.get("name", "")) + len(f.get("value", ""))
    return size


def _chunk_embeds(
    embeds: list[dict], max_embeds: int = DISCORD_MAX_EMBEDS_PER_MESSAGE, max_total: int = 5500
) -> list[list[dict]]:
    """
    Regroupe les embeds par message Discord : max 10 embeds ET total
    <= max_total caractères (Discord rejette tout message > 6000 au total,
    même si chaque embed est individuellement sous les 4096).
    """
    chunks: list[list[dict]] = []
    current: list[dict] = []
    current_size = 0
    for embed in embeds:
        size = _embed_size(embed)
        if current and (len(current) >= max_embeds or current_size + size > max_total):
            chunks.append(current)
            current, current_size = [], 0
        current.append(embed)
        current_size += size
    if current:
        chunks.append(current)
    return chunks


def send_embeds(webhook_url: str, embeds: list[dict], timeout: int = 30) -> list[str]:
    """
    POST par paquets d'embeds (limite Discord 10/message et 6000 caractères
    cumulés), retry sur 429. Retourne les IDs des messages créés (grâce à
    ?wait=true) : indispensables pour supprimer plus tard le résumé précédent.
    """
    url = webhook_url + ("&wait=true" if "?" in webhook_url else "?wait=true")
    message_ids: list[str] = []
    for chunk in _chunk_embeds(embeds):
        payload = json.dumps(_embeds_payload(chunk), ensure_ascii=False).encode("utf-8")
        for attempt in range(4):
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json", **_discord_headers()},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                if raw:
                    try:
                        mid = json.loads(raw).get("id")
                        if mid:
                            message_ids.append(str(mid))
                    except (ValueError, AttributeError):
                        pass
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:300]
                if e.code == 429 and attempt < 3:
                    wait = 2.0
                    try:
                        wait = float(json.loads(body).get("retry_after", wait))
                    except Exception:
                        pass
                    time.sleep(min(wait, 30))
                    continue
                raise RuntimeError(f"Discord HTTP {e.code}: {body}") from e
            except urllib.error.URLError as e:
                raise RuntimeError(f"Discord injoignable: {e.reason}") from e
    return message_ids


def delete_webhook_message(webhook_url: str, message_id: str, timeout: int = 30) -> None:
    """DELETE /webhooks/{id}/messages/{message_id} — un webhook ne peut
    supprimer que ses propres messages, et il faut connaître leur ID."""
    base = webhook_url.split("?")[0].rstrip("/")
    req = urllib.request.Request(
        f"{base}/messages/{message_id}",
        headers=_discord_headers(),
        method="DELETE",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        if e.code != 404:  # déjà supprimé / ID inconnu : pas bloquant
            raise RuntimeError(f"Discord DELETE HTTP {e.code}") from e


# --------------------------------------------------------------------------
# État (anti-doublon persistant)
# --------------------------------------------------------------------------
def load_state(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(path: Path, state: dict[str, str], now: datetime) -> None:
    cutoff = now - timedelta(days=STATE_TTL_DAYS)
    pruned = {}
    for fp, seen_at in state.items():
        try:
            if datetime.fromisoformat(seen_at) >= cutoff:
                pruned[fp] = seen_at
        except Exception:
            pruned[fp] = seen_at
    path.write_text(json.dumps(pruned, ensure_ascii=False, indent=1), encoding="utf-8")


# --------------------------------------------------------------------------
# Boucle principale
# --------------------------------------------------------------------------
def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%d/%m/%Y %H:%M:%S')}] {msg}", flush=True)


def run_once(cfg: Config, *, dry_run: bool, force_send: bool, first_loop_cycle: bool) -> int:
    now = datetime.now(timezone.utc)
    payload = fetch_disruptions(cfg.prim_api_key)
    relevant = select_relevant(payload, cfg.bus_lines)

    state = load_state(cfg.state_file)
    # 1er cycle réussi uniquement (marqueur posé en fin de cycle) : si le
    # fetch échoue, le cycle suivant reste un "premier cycle".
    is_first_cycle = "__initialised__" not in state and first_loop_cycle

    to_send: list[RelevantDisruption] = []
    for item in relevant:
        if item.fingerprint in state:
            continue
        if is_first_cycle and not force_send and not cfg.send_initial:
            continue  # on enregistre sans envoyer (premier démarrage "silencieux")
        to_send.append(item)

    for item in relevant:
        state.setdefault(item.fingerprint, now.isoformat())
    state.setdefault("__initialised__", now.isoformat())

    # Dernière actualisation pour l'embed de fin de vague : le lastUpdate le
    # plus récent parmi les perturbations suivies (informatif en relatif).
    # Le lastUpdatedDate du bulk, lui, est régénéré à chaque appel -> toujours
    # "à l'instant" ; on ne s'en sert qu'en secours.
    known = [i.disruption.get("lastUpdate") for i in relevant if i.disruption.get("lastUpdate")]
    last_update = max(known) if known else payload.get("lastUpdatedDate")

    if dry_run:
        # Aperçu complet au format d'envoi, perturbations déjà connues incluses
        # (pratique pour prévisualiser le rendu sans rien poster).
        log(f"[dry-run] {len(relevant)} perturbation(s) bus pour {cfg.bus_lines}, dont {len(to_send)} nouvelle(s) à envoyer :")
        for i, item in enumerate(relevant, 1):
            log(f"----- embed {i}/{len(relevant)} -----")
            text = preview_embed(build_embed(item, cfg.use_line_emojis))
            try:
                print(text, flush=True)
            except UnicodeEncodeError:  # console Windows cp1252 hors passage par main()
                sys.stdout.buffer.write((text + "\n").encode("utf-8", "replace"))
                sys.stdout.buffer.flush()
        if relevant:
            log("----- embed de fin de vague -----")
            print(preview_embed(build_summary_embed(last_update)), flush=True)
        return 0

    if to_send:
        embeds = [build_embed(item, cfg.use_line_emojis) for item in to_send]
        send_embeds(cfg.discord_webhook_url, embeds)
        # Dernier embed de la vague : les autres lignes circulent normalement.
        # L'ancien résumé (s'il est suivi) est supprimé AVANT d'en poster un
        # neuf : un seul résumé à la fois dans le salon, toujours frais.
        old_summary_id = state.get("__summary_message_id__")
        if old_summary_id:
            try:
                delete_webhook_message(cfg.discord_webhook_url, old_summary_id)
            except Exception as e:  # ne jamais bloquer la vague pour un ménage
                log(f"Nettoyage de l'ancien résumé ignoré : {e}")
            state.pop("__summary_message_id__", None)
        new_ids = send_embeds(
            cfg.discord_webhook_url, [build_summary_embed(last_update)]
        ) or []
        if new_ids:
            state["__summary_message_id__"] = new_ids[0]
        log(f"Envoyé {len(to_send)} perturbation(s) sur Discord (bus {cfg.bus_lines}).")
    else:
        log(f"Aucune nouveauté pour les bus {cfg.bus_lines} ({len(relevant)} perturbation(s) en cours au total).")

    save_state(cfg.state_file, state, now)
    return 0


def main(argv: list[str] | None = None) -> int:
    try:  # console Windows cp1252 : éviter les écrans d'erreur sur les accents
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="Webhook Discord info trafic bus IDFM (PRIM)")
    parser.add_argument("--once", action="store_true", help="Un seul passage : envoie les perturbations actuelles puis s'arrête")
    parser.add_argument("--dry-run", action="store_true", help="Affiche ce qui serait envoyé, sans poster sur Discord (et sans toucher à l'état)")
    parser.add_argument("--lines", default=None, help="Lignes bus, ex. --lines 114,75 (prioritaire sur BUS_LINES)")
    parser.add_argument("--interval", type=int, default=None, help="Intervalle de polling en secondes (prioritaire sur POLL_INTERVAL_SECONDS)")
    parser.add_argument("--no-initial", action="store_true", help="Au premier démarrage, n'envoie pas les perturbations déjà en cours")
    args = parser.parse_args(argv)

    cfg = Config.from_env(
        lines_override=args.lines, allow_missing_webhook=args.dry_run
    )
    if args.interval:
        cfg.poll_interval = max(60, args.interval)
    if args.no_initial:
        cfg.send_initial = False

    if args.once:
        try:
            return run_once(cfg, dry_run=args.dry_run, force_send=True, first_loop_cycle=False)
        except RuntimeError as e:
            log(f"Erreur : {e}")
            return 1

    log(f"Démarré. Bus suivis : {cfg.bus_lines} | polling toutes les {cfg.poll_interval} s | Ctrl+C pour arrêter.")
    first = True
    while True:
        try:
            run_once(cfg, dry_run=args.dry_run, force_send=False, first_loop_cycle=first)
        except RuntimeError as e:
            log(f"Erreur (on réessaiera au prochain cycle) : {e}")
        first = False
        try:
            time.sleep(cfg.poll_interval)
        except KeyboardInterrupt:
            log("Arrêté.")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
