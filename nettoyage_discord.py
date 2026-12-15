#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nettoyage des anciens messages du webhook dans un salon Discord.

Un webhook ne peut supprimer QUE ses propres messages, et seulement si on
connaît leurs IDs (`DELETE /webhooks/{id}/messages/{message_id}`).
Deux façons de retrouver les IDs des messages déjà postés :

1) Par liens : clic droit sur le message -> "Copier le lien du message",
   puis `python nettoyage_discord.py <lien1> <lien2> --execute`

2) Par balayage du salon avec un bot Discord (token bot + ID du salon) :
   le bot liste les messages récents du salon, on garde ceux dont
   `webhook_id` est celui de NOTRE webhook, puis on les supprime.
   `python nettoyage_discord.py --salon 123... --limite 200 --execute`

Sans --execute : aperçu seulement (dry-run), rien n'est supprimé.
Secrets (.env) : DISCORD_WEBHOOK_URL (déjà présent), et pour la méthode 2
DISCORD_BOT_TOKEN + DISCORD_CHANNEL_ID.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import webhook_idfm_bus as wh  # noqa: E402

DISCORD_API = "https://discord.com/api/v10"


def parse_message_id(value: str) -> str | None:
    """Extrait l'ID de message d'un lien Discord ou d'un ID brut."""
    value = value.strip()
    match = re.search(r"/channels/\d+/\d+/(\d+)", value)
    if match:
        return match.group(1)
    if re.fullmatch(r"\d{17,20}", value):
        return value
    return None


def webhook_id_from_url(webhook_url: str) -> str | None:
    match = re.search(r"/webhooks/(\d+)", webhook_url or "")
    return match.group(1) if match else None


def filter_own_messages(messages: list[dict], webhook_id: str | None, limit: int) -> list[dict]:
    """Garde les messages postés par NOTRE webhook (webhook_id du message)."""
    own = [
        m for m in messages
        if webhook_id and str(m.get("webhook_id", "")) == str(webhook_id)
    ]
    return own[:limit]


def describe(message: dict) -> str:
    embeds = message.get("embeds") or []
    title = (embeds[0].get("title") if embeds else "") or ""
    content = (message.get("content") or "").splitlines()[0] if message.get("content") else ""
    label = title or content or "(embed sans titre)"
    return f"{message.get('id')}  {message.get('timestamp', '?')}  {label[:80]}"


def fetch_channel_messages(bot_token: str, channel_id: str, limit: int) -> list[dict]:
    """GET /channels/{id}/messages paginé (le bot doit voir le salon)."""
    messages: list[dict] = []
    before: str | None = None
    while len(messages) < limit:
        url = f"{DISCORD_API}/channels/{channel_id}/messages?limit=100"
        if before:
            url += f"&before={before}"
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bot {bot_token}", **wh._discord_headers()},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                batch = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200]
            raise RuntimeError(
                f"Discord HTTP {e.code} en lisant le salon : {body}. "
                "Vérifie le token du bot, l'ID du salon, et que le bot est "
                "invité dans le serveur avec accès au salon (View Channel + "
                "Read Message History)."
            ) from e
        if not batch:
            break
        messages.extend(batch)
        before = batch[-1].get("id")
        if len(batch) < 100:
            break
    return messages[:limit]


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="Supprimer d'anciens messages du webhook (par liens ou par balayage bot)")
    parser.add_argument("liens", nargs="*", help="Liens Discord de messages (clic droit -> Copier le lien) ou IDs bruts")
    parser.add_argument("--salon", default=None, help="ID du salon à balayer (méthode bot), ou DISCORD_CHANNEL_ID dans .env")
    parser.add_argument("--limite", type=int, default=100, help="Nb max de messages à examiner/supprimer (défaut 100)")
    parser.add_argument("--execute", action="store_true", help="Supprime vraiment. Sans ce flag : aperçu seulement")
    args = parser.parse_args(argv)

    wh.load_env(Path(__file__).with_name(".env"))
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url or "COLLE_TON_URL_WEBHOOK_ICI" in webhook_url:
        print("DISCORD_WEBHOOK_URL manquante dans .env.", file=sys.stderr)
        return 2
    webhook_id = webhook_id_from_url(webhook_url)

    targets: list[tuple[str, str]] = []  # (message_id, libellé)
    if args.liens:
        for raw in args.liens:
            mid = parse_message_id(raw)
            if not mid:
                print(f"Lien/ID invalide ignoré : {raw}", file=sys.stderr)
                continue
            targets.append((mid, mid))
    else:
        channel_id = args.salon or os.environ.get("DISCORD_CHANNEL_ID", "").strip()
        bot_token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        if not channel_id or not bot_token:
            parser.error(
                "Donne soit des liens de messages, soit --salon <ID> avec "
                "DISCORD_BOT_TOKEN (et DISCORD_CHANNEL_ID) dans .env."
            )
        fetched = fetch_channel_messages(bot_token, channel_id, args.limite)
        own = filter_own_messages(fetched, webhook_id, args.limite)
        targets = [(m["id"], describe(m)) for m in own]

    if not targets:
        print("Aucun message du webhook trouvé à supprimer.")
        return 0

    print(f"{len(targets)} message(s) du webhook ciblé(s) :")
    for _mid, label in targets:
        print(f"  {label}")

    if not args.execute:
        print("\n[dry-run] Rien supprimé. Relance avec --execute pour supprimer.")
        return 0

    ok = 0
    for mid, _label in targets:
        try:
            wh.delete_webhook_message(webhook_url, mid)
            ok += 1
        except Exception as e:
            print(f"  Échec pour {mid} : {e}", file=sys.stderr)
    print(f"Supprimé : {ok}/{len(targets)} message(s).")
    return 0 if ok == len(targets) else 1


if __name__ == "__main__":
    raise SystemExit(main())
