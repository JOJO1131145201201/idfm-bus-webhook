# Webhook Discord — Info trafic bus IDFM (API PRIM)

Envoie sur Discord les perturbations des **lignes de bus précises** que tu
configures, récupérées en temps réel depuis l'API PRIM d'Île-de-France
Mobilités (endpoint bulk « Messages Info Trafic »).

- 1 seul appel API par cycle (l'endpoint bulk renvoie toutes les
  perturbations + les lignes/arrêts impactés, on filtre ensuite).
- Anti-doublon : seules les perturbations **nouvelles ou mises à jour**
  sont envoyées (empreinte `id + lastUpdate` dans `etat.json`).
- Bibliothèque standard Python uniquement : rien à `pip install`.

## 1. Récupérer tes 2 secrets

### Clé API PRIM (gratuite)
1. Crée un compte sur <https://prim.iledefrance-mobilites.fr>
2. Menu personnel → **« Mes jetons d'authentification »** → onglet **API**
3. **« Générer mon token »** → copie-le immédiatement (il n'est visible qu'une fois).

Quota par défaut : **1000 requêtes/jour par API** (5 req/s). Avec un polling
toutes les 5 min : 288/jour, tranquille.

### URL du webhook Discord
Discord, en étant admin du serveur : **Paramètres du serveur → Intégrations →
Webhooks → Nouveau webhook** → choisis le salon de destination →
**Copier l'URL du webhook**.

## 2. Installer Python
Python ≥ 3.10 sur <https://www.python.org/downloads/> — sur Windows, coche
**« Add python.exe to PATH »** pendant l'installation.
(Sous Windows, alternative : `winget install --id Python.Python.3.12 --scope user`)

Optionnel sous Windows : `pip install tzdata` (fuseaux Europe/Paris parfaits
dans les embeds ; sans, les horaires PRIM sont affichés tels quels).

## 3. Configurer
Copie `.env.example` en `.env`, puis remplis :

```ini
PRIM_API_KEY=...
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
BUS_LINES=169,171,260,30,70,82,PC
POLL_INTERVAL_SECONDS=300
SEND_INITIAL=true
```

`BUS_LINES` = les numéros **affichés sur le bus**, séparés par des virgules
(`PC` seul = la famille PC1/PC2/PC3). Astuce : tu peux aussi mettre un ID complet
`line:IDFM:C0xxxxx` si un numéro court est ambigu entre réseaux.
Ne partage jamais ton `.env` (clé + webhook = pouvoir de spam).

## 4. Tester puis lancer

```bash
cd webhook_idfm_bus

# Aperçu sans rien envoyer sur Discord :
python webhook_idfm_bus.py --once --dry-run

# Un envoi réel des perturbations en cours pour tes lignes :
python webhook_idfm_bus.py --once

# Mode continu (polling toutes les 300 s, envoie seulement le nouveau) :
python webhook_idfm_bus.py
```

Sur Discord, chaque perturbation arrive en **embed** (regroupés par 10
maximum), au format des annonces d'origine :

> **🚌 Ligne 70 — 🚧 Travaux** (titre ; les `:70:` littéraux ne se rendent
> pas dans un titre Discord, ils sont dans la description)
>
> :construction: ⚠:oncoming_bus: Lignes :70: - Du samedi 17 octobre 2026 à 12:39 au mardi 22 décembre 2026 à 03:00
>
> (texte PRIM nettoyé du HTML, mentions de lignes remplacées par leurs emojis)
>
> Reprise estimée : **mardi 22 décembre 2026, à partir de 03h00**
>
> Raison : **travaux**
>
> :x: Les arrêts **Cité - Palais de Justice**, **Hôtel de Ville**, **Mazarine** et **Saint-Michel** ne seront pas desservis.
>
> Veuillez nous excuser pour la gêne occasionnée.
>
> Lignes concernées
> :70:

Aucune mention de source, aucun champ technique. La couleur de l'embed
garde la gravité : rouge = bloquant, orange = perturbé, bleu = information.

À la fin de chaque vague envoyée, un dernier embed part :
« :white_check_mark: **Les autres lignes de bus de Rives Gauche circulent
normalement** », avec en petit en bas « Dernière actualisation : il y a … »
(d'après l'horodatage PRIM du cycle). Il n'est envoyé que si la vague
contient au moins une perturbation nouvelle. Son ID de message est gardé
dans `etat.json` : à la vague suivante, l'ancien résumé est **supprimé**
avant le nouveau (un seul résumé à la fois dans le salon).
Les arrêts sont triés alphabétiquement (l'ordre PRIM est instable d'un
appel à l'autre) ; le « report aux arrêts », quand PRIM le donne, est dans
le texte du détail.

## Nettoyer les anciens messages déjà postés
Un webhook ne supprime que ses propres messages, s'il connaît leurs IDs.
Les messages postés avant le suivi d'ID ne peuvent pas être retrouvés par le
webhook seul — deux méthodes via `nettoyage_discord.py` (aperçu sans
`--execute`, suppression avec) :

1. **Par liens** (simple, au cas par cas) : clic droit sur le message →
   « Copier le lien du message », puis :
   ```bash
   python nettoyage_discord.py "LIEN1" "LIEN2"          # aperçu
   python nettoyage_discord.py "LIEN1" "LIEN2" --execute
   ```
2. **Par balayage du salon** (automatique) : crée un bot Discord
   (discord.dev → New Application → Bot → Reset Token ; invite-le dans ton
   serveur avec les permissions *View Channel* + *Read Message History*).
   **Aucun hébergement requis** : le script n'ouvre pas de connexion
   permanente, il fait juste 1 appel REST ponctuel pour lister les
   messages puis les supprimer — le bot reste « offline », ton PC n'a
   besoin d'être allumé que le temps de lancer la commande, et tu peux
   ensuite désactiver/résilier le token du bot.
   puis mets `DISCORD_BOT_TOKEN=...` et `DISCORD_CHANNEL_ID=<id du salon>`
   dans `.env`, et :
   ```bash
   python nettoyage_discord.py --limite 200            # aperçu
   python nettoyage_discord.py --limite 200 --execute
   ```
   Le bot liste les messages récents, seuls ceux de TON webhook
   (`webhook_id` correspondant à l'URL du `.env`) sont ciblés.

**Badges de ligne** : un envoi webhook/API ne rend pas les shortcodes tapés
au clavier (`:70:` resterait littéral, y compris dans la description).
Le code utilise donc la syntaxe complète `<:70:ID>` avec les IDs relevés
sur le serveur final (mapping `LINE_EMOJI_IDS` dans le script : 169, 171,
260, 30, 70, 82). Dans le **titre**, même la syntaxe complète ne rend pas :
le titre reste en emoji Unicode (« 🚌 Ligne 70 — 🚧 Travaux »).
Lignes sans emoji dans le mapping → numéro en gras. PC1/PC2/PC3 utilisent
tous l'emoji `:PC:` du serveur. Dans le détail PRIM, les mentions
« ligne 70 » / « bus PC2 » sont aussi remplacées par l'emoji de la ligne
(le contexte « ligne/bus » est exigé pour ne pas toucher aux dates), et
les noms d'arrêts impactés sont mis en gras. Si un emoji est recréé, son
ID change : mets à jour le mapping. `LINE_EMOJIS=false` dans `.env`
désactive tous les badges (gras seul).

Pour que ça tourne 24/7, laisse la fenêtre ouverte sur ta machine, ou mets-le
sur un petit serveur/VPS (le script ne dépend de rien). Sous Windows avancé :
tâche planifiée qui lance `python webhook_idfm_bus.py --once` toutes les
5 minutes (l'état `etat.json` évite les doublons entre deux lancements).

## Hébergement 24/7 — GitHub Actions (gratuit, PC éteint possible)
Le workflow `.github/workflows/bot.yml` lance `python webhook_idfm_bus.py --once`
toutes les 5 minutes sur les serveurs GitHub, puis commit `etat.json` pour
conserver l'anti-doublon entre les passages (aucune vague en double).
Limites GitHub : les cron peuvent être retardés de quelques minutes sous
charge ; quota PRIM inchangé (288 req/jour à ce rythme).

Mise en place (une fois) :
1. Pousse ce dossier dans un repo GitHub **public** (obligatoire pour des
   Actions gratuites illimitées ; le code ne contient aucun secret).
2. Dans le repo : *Settings → Secrets and variables → Actions*, ajoute :
   - `PRIM_API_KEY` (ton token PRIM)
   - `DISCORD_WEBHOOK_URL` (URL du webhook)
3. *Actions → Info trafic bus IDFM → Run workflow* pour tester un passage
   manuel. Ensuite le cron prend le relais tout seul.

Ne commit **jamais** le `.env` (il est dans `.gitignore`) : sur Actions, les
secrets viennent des *Secrets* GitHub, pas du repo.

## Dépannage

| Symptôme | Cause probable |
|---|---|
| `PRIM refuse la clé API (401)` | Token PRIM faux/régénéré. L'en-tête envoyé est `apiKey: <token>` ; régénère un token dans « Mes jetons d'authentification » et mets-le dans `.env` (sans espaces ni guillemets). |
| `quota dépassé (429)` | Polling trop fréquent pour 1000 req/jour. Remonte `POLL_INTERVAL_SECONDS` à 300 (288/jour) ou demande une augmentation de quota sur PRIM (« Ma consommation API »). |
| `Discord HTTP 404` | URL de webhook supprimée/régénérée côté Discord : recopie l'URL actuelle du webhook. |
| Rien n'arrive mais « Aucune nouveauté » | Normal s'il n'y a pas de perturbation sur tes lignes. Vérifie `BUS_LINES` : ce sont les numéros affichés (ex. `114`), pas les codes internes. Teste avec `--once --dry-run`. |
| `python introuvable` / ouvre le Microsoft Store | Python pas dans le PATH : réinstalle depuis python.org en cochant « Add python.exe to PATH », ou ajoute `C:\Users\<ton_nom>\AppData\Local\Programs\Python\Python312` au PATH utilisateur et rouvre le terminal. |

## Tests
```bash
python -m unittest -v   # hors-ligne, aucun appel réseau
```

Source des données : API PRIM Île-de-France Mobilités,
`GET https://prim.iledefrance-mobilites.fr/marketplace/disruptions_bulk/disruptions/v2`
(licence Mobilité). Données © Île-de-France Mobilités / opérateurs.
