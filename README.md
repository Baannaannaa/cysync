# Synchroniser l'emploi du temps CELCAT de CY Tech avec Google Agenda

Ce petit outil Python récupère le planning CELCAT via le portail étudiant ou lit un flux iCalendar (ICS), puis crée, met à jour et supprime les séances correspondantes dans un **calendrier Google dédié** (`CY Tech — Emploi du temps`). Les autres événements de Google Agenda ne sont jamais touchés.

Le calendrier de CY Cergy Paris Université est accessible ici : [celcat-calendar.cyu.fr](https://celcat-calendar.cyu.fr/). Le portail affiche une connexion CELCAT. Je n'ai pas pu vérifier depuis l'extérieur si CYU a activé l'abonnement iCalendar pour les comptes étudiants : CELCAT sait fournir des flux ICS, mais l'activation et les boutons proposés dépendent de la configuration de l'université.

## 1. Récupération depuis CELCAT CYU

Le bouton **Partager** de CYU fournit des URL `/cal?...` de vue web, pas des flux ICS. L'application CELCAT utilise néanmoins des requêtes JSON pour afficher les séances. Un ancien projet étudiant [CY-Celcat](https://github.com/Obito1903/CY-celcat) documente les requêtes du portail historique CYU (`services-web.u-cergy.fr/calendar`) et a été archivé. Le script propose donc aussi un connecteur direct CELCAT pour le portail actuel `celcat-calendar.cyu.fr` ; l'authentification et les endpoints peuvent évoluer. Il n'envoie tes identifiants qu'au portail CELCAT de CYU et utilise ta session locale.

Définis tes identifiants CELCAT dans l'environnement (ne les mets pas dans un fichier versionné) :

```bash
export CELCAT_USERNAME='ton_identifiant_CYU'
export CELCAT_PASSWORD='ton_mot_de_passe_CYU'
```

Sous PowerShell :

```powershell
$env:CELCAT_USERNAME = 'ton_identifiant_CYU'
$env:CELCAT_PASSWORD = 'ton_mot_de_passe_CYU'
```

Puis récupère une fenêtre de planning (simulation par défaut) :

```bash
python sync_cytech_calendar.py --celcat --from 2026-09-01 --to 2027-02-01
```

Vérifie la liste des cours annoncée. Pour les écrire dans le calendrier Google dédié :

```bash
python sync_cytech_calendar.py --celcat --from 2026-09-01 --to 2027-02-01 --apply
```

Le script récupère l'identifiant étudiant obtenu à la connexion et utilise l'API de calendrier web CELCAT pour demander les séances et leurs détails. Ce connecteur est basé sur le fonctionnement documenté de l'ancienne application CY-Celcat, mais n'a pas encore été validé avec ton compte ni les endpoints actuels : commence impérativement par la simulation. La première exécution nécessitera aussi `credentials.json` OAuth Google tel que décrit ci-dessous.

Si tu obtiens une erreur CELCAT, ne partage pas ton mot de passe ou les cookies. Le portail a pu modifier ses routes ou son mode d'authentification ; il faudra alors examiner les requêtes réseau de la page de calendrier (onglet Réseau des outils développeur) et adapter le connecteur.

## 2. Configurer Google Calendar API (une seule fois)

1. Dans [Google Cloud Console](https://console.cloud.google.com/), crée/sélectionne un projet et active **Google Calendar API**.
2. Configure l'écran de consentement OAuth.
3. Crée un identifiant OAuth de type **Application de bureau** et télécharge le JSON sous le nom `credentials.json` dans ce dossier.
4. Garde `credentials.json` et le futur `token.json` privés ; ne les partage pas et ne les ajoute pas à un dépôt public.

## 3. Installer et lancer

Python 3.10 ou plus récent est recommandé.

```bash
python -m venv .venv
source .venv/bin/activate       # Windows : .venv\\Scripts\\activate
python -m pip install -r requirements.txt
```

Pour le mode ICS facultatif, définis l'URL sans la publier dans un dépôt :

```bash
export CYTECH_ICAL_URL='COLLE_ICI_TON_URL_ICS'
```

Sous PowerShell :

```powershell
$env:CYTECH_ICAL_URL = 'COLLE_ICI_TON_URL_ICS'
```

Mode CELCAT (recommandé pour le portail CYU) :

```bash
python sync_cytech_calendar.py --celcat --from 2026-09-01 --to 2027-02-01
```

Mode ICS, si tu as un vrai lien d'abonnement `.ics` :

```bash
python sync_cytech_calendar.py
```

La première authentification Google ouvre une page de connexion/autorisation. Vérifie les séances indiquées en simulation. Quand le résultat est correct, applique les changements :

```bash
python sync_cytech_calendar.py --apply
```

Le programme crée automatiquement le calendrier dédié et conserve l'identifiant Google de chaque séance grâce aux propriétés privées de l'événement. Les séances modifiées sont mises à jour et les séances disparues de la source sont retirées **dans la plage de dates synchronisée**, sans toucher aux événements manuels. Les écritures Google sont espacées et les erreurs temporaires de quota réessayées avec temporisation progressive.

## 4. Synchronisation régulière

Le script ne tourne pas en continu. Planifie son exécution avec le Planificateur de tâches Windows, `cron` ou un timer systemd. Utilise le même compte système et garde `token.json` accessible pour l'authentification silencieuse. Une fréquence quotidienne ou toutes les quelques heures est généralement suffisante. Google récupère aussi les calendriers auxquels on s'abonne par URL, mais sa fréquence de rafraîchissement n'est pas contrôlée par ce script ; ici, c'est le script qui pousse les mises à jour dans les événements Google.

Exemple cron (exécution chaque heure, modifier les chemins) :

```cron
0 * * * * cd /chemin/vers/cysync && CYTECH_ICAL_URL='URL_ICS' /chemin/vers/cysync/.venv/bin/python sync_cytech_calendar.py --apply
```

Évite de placer l'URL privée en clair dans une crontab consultable par d'autres utilisateurs : préfère un fichier d'environnement protégé (`chmod 600`) ou un gestionnaire de secrets.

## Limites et précautions

- Pour le mode CELCAT, commence par une simulation et vérifie les séances avant toute écriture dans Google Agenda.
- Le script refuse un planning vide pour éviter une suppression accidentelle. Les suppressions sont bornées à l'intervalle de dates demandé avec `--from` et `--to`.
- Les identifiants CELCAT et les données de planning sont confidentiels. Évite de les enregistrer dans un dépôt, de les partager ou de les intégrer dans des journaux publics.
- Le connecteur CELCAT est basé sur des routes d'une ancienne application étudiante CYU ; il peut nécessiter une adaptation si le portail actuel a changé ses routes ou son mode de connexion.
- En mode ICS, un flux limité dans le temps ne permet pas de synchroniser au-delà de sa période. Les suppressions sont bornées à l'intervalle de dates reçu.
- Si l'URL est privée, son contenu est téléchargé depuis ton ordinateur. Le script ne transmet pas l'URL à un serveur tiers, hors requête vers le serveur du flux et Google lors des appels Calendar API.
- Pour changer les autorisations OAuth stockées, supprime `token.json` puis relance le programme.
