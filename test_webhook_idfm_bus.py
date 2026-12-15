#!/usr/bin/env python3
"""Tests hors-ligne (aucun appel réseau). Lancer : python -m unittest -v"""

import importlib.util
import sys
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "webhook_idfm_bus", Path(__file__).with_name("webhook_idfm_bus.py")
)
mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mod  # requis par @dataclass pendant exec_module
_spec.loader.exec_module(mod)


def sample_payload() -> dict:
    """Payload bulk PRIM reconstitué d'après le schéma officiel vérifié."""
    return {
        "lastUpdatedDate": "20250113T172013",
        "disruptions": [
            {
                "id": "aaaaaaaa-1111-1111-1111-111111111111",
                "applicationPeriods": [{"begin": "20250113T180000", "end": "20250113T230000"}],
                "lastUpdate": "20250113T172013",
                "cause": "PERTURBATION",
                "severity": "BLOQUANTE",
                "tags": [],
                "title": "Bus 114 : arrêts non desservis",
                "message": "<p>La ligne <b>114</b> est déviée.</p>",
                "shortMessage": "Déviation",
            },
            {
                "id": "bbbbbbbb-2222-2222-2222-222222222222",
                "applicationPeriods": [{"begin": "20250114T050000", "end": "20250120T050000"}],
                "lastUpdate": "20250113T170000",
                "cause": "TRAVAUX",
                "severity": "PERTURBEE",
                "tags": [],
                "title": "Bus 75 : travaux",
                "message": "<p>Travaux rue X</p>",
                "shortMessage": "Travaux",
            },
            {
                "id": "cccccccc-3333-3333-3333-333333333333",
                "applicationPeriods": [{"begin": "20250113T180000", "end": "20250113T230000"}],
                "lastUpdate": "20250113T172013",
                "cause": "PERTURBATION",
                "severity": "BLOQUANTE",
                "tags": [],
                "title": "Métro 1 : arrêt",
                "message": "<p>Incident</p>",
                "shortMessage": "Incident",
            },
        ],
        "lines": [
            {
                "id": "line:IDFM:C000114",
                "name": "114",
                "shortName": "114",
                "mode": "Bus",
                "networkId": "network:IDFM:Operator_100",
                "impactedObjects": [
                    {
                        "type": "stop_point",
                        "id": "stop_point:IDFM:12345",
                        "name": "Rue du Parc - Vaillant Couturier",
                        "disruptionIds": ["aaaaaaaa-1111-1111-1111-111111111111"],
                    },
                    {
                        "type": "line",
                        "id": "line:IDFM:C000114",
                        "name": "114",
                        "disruptionIds": ["aaaaaaaa-1111-1111-1111-111111111111"],
                    },
                ],
            },
            {
                "id": "line:IDFM:C000075",
                "name": "75",
                "shortName": "75",
                "mode": "Bus",
                "networkId": "network:IDFM:Operator_100",
                "impactedObjects": [
                    {
                        "type": "line",
                        "id": "line:IDFM:C000075",
                        "name": "75",
                        "disruptionIds": ["bbbbbbbb-2222-2222-2222-222222222222"],
                    }
                ],
            },
            {
                "id": "line:IDFM:C000001",
                "name": "1",
                "shortName": "1",
                "mode": "Metro",
                "networkId": "network:IDFM:Operator_100",
                "impactedObjects": [
                    {
                        "type": "line",
                        "id": "line:IDFM:C000001",
                        "name": "1",
                        "disruptionIds": ["cccccccc-3333-3333-3333-333333333333"],
                    }
                ],
            },
        ],
    }


class TestSelection(unittest.TestCase):
    def test_filtre_bus_et_ligne_precise(self):
        items = mod.select_relevant(sample_payload(), ["114"])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].line_labels, ["114"])
        self.assertEqual(items[0].impacted_stop_names, ["Rue du Parc - Vaillant Couturier"])

    def test_plusieurs_lignes(self):
        items = mod.select_relevant(sample_payload(), ["114", "75"])
        self.assertEqual(len(items), 2)
        # La perturbation bloquante passe avant celle perturbée.
        self.assertEqual(items[0].disruption["severity"], "BLOQUANTE")

    def test_match_par_id_complet(self):
        items = mod.select_relevant(sample_payload(), ["line:IDFM:C000075"])
        self.assertEqual([i.line_labels for i in items], [["75"]])

    def test_pc_etend_pc1_pc2_pc3(self):
        payload = sample_payload()
        # La ligne "75" de la fixture devient la circulaire PC2.
        payload["lines"][1]["shortName"] = "PC2"
        payload["lines"][1]["name"] = "PC2"
        items = mod.select_relevant(payload, ["PC"])
        self.assertEqual([i.line_labels for i in items], [["PC2"]])
        # PC2 explicite fonctionne aussi, et PC n'attrape pas le bus 114.
        self.assertEqual(len(mod.select_relevant(payload, ["PC2"])), 1)

    def test_pc_metro_exclu(self):
        payload = sample_payload()
        payload["lines"][2]["shortName"] = "PC1"  # mode Metro : doit rester exclu
        items = mod.select_relevant(payload, ["PC"])
        self.assertNotIn("cccccccc-3333-3333-3333-333333333333", [i.disruption["id"] for i in items])

    def test_mode_metro_exclu_meme_si_numero_pare(self):
        payload = sample_payload()
        payload["lines"][2]["shortName"] = "114"  # un "114" métro ne doit pas passer
        items = mod.select_relevant(payload, ["114"])
        self.assertNotIn("cccccccc-3333-3333-3333-333333333333", [i.disruption["id"] for i in items])


class TestEmbed(unittest.TestCase):
    def test_embed_format_origine_sans_source(self):
        item = mod.select_relevant(sample_payload(), ["114"])[0]
        embed = mod.build_embed(item)
        # Titre court en Unicode (les ':114:' littéraux ne rendent pas en titre)
        self.assertEqual(embed["title"], "🚌 Ligne 114 — ⚠️ Perturbation")
        desc = embed["description"]
        # En-tête d'origine, dates FR complètes (13/01/2025 = lundi)
        self.assertTrue(
            desc.startswith(
                "⚠:oncoming_bus: Lignes **114** - Du lundi 13 janvier 2025 à 18:00 "
                "au lundi 13 janvier 2025 à 23:00\n\n"
            )
        )
        # Détail nettoyé, arrêts en :x:, excuse, bloc final lignes concernées
        self.assertIn("La ligne 114 est déviée.", desc)
        self.assertNotIn("<p>", desc)
        self.assertIn(
            ":x: Les arrêts **Rue du Parc - Vaillant Couturier** ne seront pas desservis.", desc
        )
        self.assertIn("Veuillez nous excuser pour la gêne occasionnée.", desc)
        self.assertTrue(desc.endswith("Lignes concernées\n**114**"))
        # Aucune source, aucun champ technique
        self.assertNotIn("Source", str(embed))
        self.assertNotIn("footer", embed)
        self.assertNotIn("fields", embed)
        self.assertEqual(embed["color"], 0xE74C3C)  # BLOQUANTE -> rouge

    def test_badge_travaux_et_fallback_sans_emoji(self):
        payload = sample_payload()
        payload["disruptions"][0]["cause"] = "TRAVAUX"
        item = mod.select_relevant(payload, ["114"])[0]
        embed = mod.build_embed(item)
        self.assertEqual(embed["title"], "🚌 Ligne 114 — 🚧 Travaux")
        self.assertTrue(embed["description"].startswith(":construction: ⚠:oncoming_bus: Lignes **114** - "))
        # Sans emojis custom : titre Unicode inchangé, badges en gras dans la description
        no_emoji = mod.build_embed(item, use_line_emojis=False)
        self.assertEqual(no_emoji["title"], "🚌 Ligne 114 — 🚧 Travaux")
        self.assertIn("Lignes **114** -", no_emoji["description"])

    def test_badges_syntaxe_complete_avec_ids_serveur_final(self):
        # Les messages API/webhook exigent <:nom:ID>, pas le shortcode clavier :70:
        self.assertEqual(mod.line_badges(["169"]), "<:169:1567644726486761493>")
        self.assertEqual(
            mod.line_badges(["169", "171"], separator=", "),
            "<:169:1567644726486761493>, <:171:1567644754735534232>",
        )
        # PC1/PC2/PC3 -> l'emoji :PC: du serveur final
        self.assertEqual(mod.line_badges(["PC1"]), "<:PC:1567644698603032597>")
        self.assertEqual(mod.line_badges(["PC3"]), "<:PC:1567644698603032597>")
        self.assertEqual(mod.line_badges(["70"], use_line_emojis=False), "**70**")

    def test_arrets_tries_alpha_et_jointure_fr(self):
        payload = sample_payload()
        payload["lines"][0]["impactedObjects"].append(
            {
                "type": "stop_point",
                "id": "stop_point:IDFM:999",
                "name": "Alpha Gare",
                "disruptionIds": ["aaaaaaaa-1111-1111-1111-111111111111"],
            }
        )
        item = mod.select_relevant(payload, ["114"])[0]
        desc = mod.build_embed(item)["description"]
        self.assertIn(
            ":x: Les arrêts **Alpha Gare** et **Rue du Parc - Vaillant Couturier** ne seront pas desservis.",
            desc,
        )

    def test_mentions_ligne_remplacees_par_emoji(self):
        out = mod.replace_line_mentions("La ligne 70 est déviée, reprise le 30 novembre.", ["70"])
        self.assertEqual(out, "La ligne <:70:1567644651819765952> est déviée, reprise le 30 novembre.")
        out_pc = mod.replace_line_mentions("Le bus PC2 est dévié via la ligne PC.", ["PC2"])
        self.assertEqual(
            out_pc,
            "Le bus <:PC:1567644698603032597> est dévié via la ligne <:PC:1567644698603032597>.",
        )
        # Ligne sans emoji connu : texte inchangé (pas de gras forcé dans le détail)
        self.assertEqual(
            mod.replace_line_mentions("La ligne 114 est déviée.", ["114"]),
            "La ligne 114 est déviée.",
        )

    def test_arrets_en_gras_dans_le_detail(self):
        out = mod.bold_stop_names(
            "Les arrêts entre Hôtel de Ville et Saint-Michel ne sont plus desservis.",
            ["Saint-Michel", "Hôtel de Ville"],
        )
        self.assertEqual(
            out,
            "Les arrêts entre **Hôtel de Ville** et **Saint-Michel** ne sont plus desservis.",
        )

    def test_details_reprise_et_raison_separes_en_gras(self):
        body = (
            "La ligne 70 est déviée. Reprise estimée : mardi 22 décembre 2026, "
            "à partir de 03h00. Raison : travaux."
        )
        self.assertEqual(
            mod.format_body_details(body),
            "La ligne 70 est déviée.\n\nReprise estimée : **mardi 22 décembre 2026, "
            "à partir de 03h00**.\n\nRaison : **travaux**.",
        )
        quand = mod.format_body_details(
            "La ligne 58 sera déviée. Quand : à partir du samedi 19 décembre 2026, "
            "jusqu'au mercredi 23 décembre 2026. Raison : travaux."
        )
        self.assertIn(
            "Quand : **à partir du samedi 19 décembre 2026, jusqu'au mercredi 23 décembre 2026**.",
            quand,
        )
        self.assertTrue(quand.rstrip().endswith("Raison : **travaux**."))
        # Sans marqueur : inchangé
        self.assertEqual(mod.format_body_details("La ligne 114 est déviée."), "La ligne 114 est déviée.")

    def test_chunking_taille_cumulee_discord(self):
        # 14 embeds de ~800 car. : 10/message dépasserait les 6000 cumulés de Discord
        embeds = [{"title": "t", "description": "x" * 800} for _ in range(14)]
        chunks = mod._chunk_embeds(embeds)
        self.assertEqual(sum(len(c) for c in chunks), 14)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 10)
            self.assertLessEqual(sum(mod._embed_size(e) for e in chunk), 5500)
        self.assertGreater(len(chunks), 1)  # au moins 2 messages
        self.assertEqual(chunks[0][0], embeds[0])  # ordre préservé

    def test_dates_fr_sans_heure_a_minuit(self):
        self.assertEqual(mod.format_date_fr("20250113T000000"), "lundi 13 janvier 2025")
        self.assertEqual(mod.format_date_fr("20250901T000000"), "lundi 1 septembre 2025")

    def test_payload_garde_le_nom_du_webhook(self):
        # Aucun username forcé : Discord affiche le nom configuré sur le webhook
        payload = mod._embeds_payload([{"title": "x"}])
        self.assertNotIn("username", payload)
        self.assertEqual(payload["embeds"], [{"title": "x"}])

    def test_troncature_discord_embed_preserve_le_final(self):
        payload = sample_payload()
        payload["disruptions"][0]["message"] = "<p>" + "x" * 9000 + "</p>"
        payload["disruptions"][0]["title"] = "T" * 9000
        item = mod.select_relevant(payload, ["114"])[0]
        embed = mod.build_embed(item)
        self.assertLessEqual(len(embed["title"]), 256)
        self.assertLessEqual(len(embed["description"]), 4096)
        # Le bloc final survit à la troncature du détail
        self.assertTrue(embed["description"].rstrip().endswith("**114**"))


class TestFingerprintEtDates(unittest.TestCase):
    def test_empeinte_change_si_last_update_change(self):
        d = sample_payload()["disruptions"][0]
        fp1 = mod.disruption_fingerprint(d)
        d2 = dict(d, lastUpdate="20250113T180000")
        self.assertNotEqual(fp1, mod.disruption_fingerprint(d2))
        self.assertEqual(fp1, mod.disruption_fingerprint(dict(d)))

    def test_format_date_prim(self):
        self.assertEqual(mod.format_prim_date("20250113T180000"), "13/01/2025 18:00")
        self.assertEqual(mod.format_prim_date("nimporte quoi"), "nimporte quoi")

    def test_parse_date_iso_utc_du_bulk(self):
        # lastUpdatedDate réel du bulk : ISO UTC avec millisecondes
        dt = mod.parse_prim_date("2026-12-15T20:14:15.745Z")
        self.assertIsNotNone(dt)
        self.assertEqual((dt.year, dt.month, dt.day, dt.hour, dt.minute), (2026, 12, 15, 20, 14))

    def test_relatif_fr(self):
        from datetime import datetime, timedelta

        now = datetime(2025, 1, 13, 18, 0, 0)
        cases = [
            (timedelta(seconds=10), "à l'instant"),
            (timedelta(minutes=5), "il y a 5 min"),
            (timedelta(hours=2), "il y a 2 h"),
            (timedelta(hours=2, minutes=15), "il y a 2 h 15"),
            (timedelta(days=3), "il y a 3 j"),
        ]
        for delta, expected in cases:
            value = (now - delta).strftime("%Y%m%dT%H%M%S")
            self.assertEqual(mod.format_relative_fr(value, now_wall=now), expected)

    def test_embed_resume_fin_de_vague(self):
        embed = mod.build_summary_embed("20250113T172013")
        self.assertEqual(
            embed["description"],
            ":white_check_mark: **Les autres lignes de bus de Rives Gauche circulent normalement**",
        )
        self.assertTrue(embed["footer"]["text"].startswith("Dernière actualisation : "))
        self.assertIn("timestamp", embed)


class TestRunOnce(unittest.TestCase):
    """Réseau simulé : fetch PRIM et POST Discord sont remplacés."""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sent: list[list[dict]] = []
        self.deleted: list[str] = []
        self._old_fetch = mod.fetch_disruptions
        self._old_send = mod.send_embeds
        self._old_delete = mod.delete_webhook_message
        mod.fetch_disruptions = lambda key: sample_payload()

        def fake_send(url, embeds):
            self.sent.append(embeds)
            return [f"msg-{len(self.sent)}"]  # IDs comme ?wait=true

        mod.send_embeds = fake_send
        mod.delete_webhook_message = lambda url, mid: self.deleted.append(mid)
        self.addCleanup(self._restore)

    def _restore(self):
        mod.fetch_disruptions = self._old_fetch
        mod.send_embeds = self._old_send
        mod.delete_webhook_message = self._old_delete

    def _cfg(self, send_initial=True):
        cfg = mod.Config(
            prim_api_key="fake",
            discord_webhook_url="https://discord.com/api/webhooks/1/x",
            bus_lines=["114"],
            send_initial=send_initial,
        )
        cfg.state_file = Path(self.tmp.name) / "etat.json"
        return cfg

    def test_once_envoie_puis_doublon_supprime(self):
        cfg = self._cfg()
        mod.run_once(cfg, dry_run=False, force_send=True, first_loop_cycle=False)
        # Appel 1 : la perturbation. Appel 2 : le résumé de fin de vague.
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len(self.sent[0]), 1)
        summary = self.sent[1][0]
        self.assertIn("Rives Gauche circulent normalement", summary["description"])
        self.assertTrue(summary["footer"]["text"].startswith("Dernière actualisation : il y a "))
        # 2e passage : même empreinte -> rien n'est renvoyé (ni vague, ni résumé)
        mod.run_once(cfg, dry_run=False, force_send=False, first_loop_cycle=False)
        self.assertEqual(len(self.sent), 2)

    def test_resume_precedent_supprime_avant_nouveau(self):
        import json

        cfg = self._cfg()
        cfg.state_file.write_text(json.dumps({"__summary_message_id__": "ancien-123"}), encoding="utf-8")
        mod.run_once(cfg, dry_run=False, force_send=True, first_loop_cycle=False)
        # L'ancien résumé est supprimé, le nouvel ID est stocké dans l'état
        self.assertEqual(self.deleted, ["ancien-123"])
        state = json.loads(cfg.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["__summary_message_id__"], "msg-2")

    def test_premier_cycle_silencieux_si_send_initial_false(self):
        cfg = self._cfg(send_initial=False)
        mod.run_once(cfg, dry_run=False, force_send=False, first_loop_cycle=True)
        self.assertEqual(self.sent, [])  # existant enregistré en silence
        mod.run_once(cfg, dry_run=False, force_send=False, first_loop_cycle=False)
        self.assertEqual(self.sent, [])

    def test_dry_run_ne_touche_pas_a_l_etat(self):
        cfg = self._cfg()
        mod.run_once(cfg, dry_run=True, force_send=True, first_loop_cycle=False)
        self.assertEqual(self.sent, [])
        self.assertFalse(cfg.state_file.exists())


if __name__ == "__main__":
    unittest.main()
