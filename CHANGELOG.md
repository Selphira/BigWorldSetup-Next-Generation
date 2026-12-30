# Changelog

## 1.0.2-beta

### Améliorations

- [Catalogue] Mise à jour des mods, plus de 500 règles supplémentaires et plus de 7500 composants pris en charge dans l'ordre par défaut (3200 auparavant).
- [Sélection] Le TP2 d'un mod s'affiche dans ses détails, et la recherche trouve aussi un mod par son TP2.
- [Sélection] [Ordre] Le nombre d'erreurs et d'avertissements restants s'affiche sur les cases "Ignorer les erreurs" et "Ignorer les avertissements".
- [Ordre] L'ordre par défaut est désormais exactement celui défini pour le jeu. L'ordre adapté aux règles des mods reste disponible dans le menu "Charger l'ordre par défaut".
- [Installation] Toutes les langues proposées par les mods peuvent être choisies dans l'ordre de priorité.

### Corrections

- [Catalogue] Les composants d'un même mod qui s'adaptent les uns aux autres ne créent plus de dépendance circulaire.
- [Catalogue] Les dépendances extraites du TP2 d'un mod se limitent au code réellement utilisé par chaque composant.
- [Catalogue] La compatibilité des composants avec EET et avec les jeux classiques est mieux détectée.
- [Sélection] Le clic droit sur un conflit visant un mod entier propose de nouveau de supprimer le composant de l'autre mod, ou de changer la réponse en cause pour un composant à questions. "Garder ce composant" trouve aussi ces solutions.
- [Sélection] Le menu du clic droit ne couvre plus tout l'écran quand il propose plus de 20 corrections : elles s'affichent dans une liste avec barre de défilement, triées par mod puis par composant.
- [Sélection] [Ordre] Le message d'une règle définie dans le TP2 d'un mod s'affiche même s'il n'est pas traduit dans la langue de l'interface, précédé de son origine.
- [Ordre] Les erreurs et avertissements ignorés sur toutes les lignes concernées n'empêchent plus de passer à la page suivante.

## 1.0.1-beta

### Corrections

- [Sélection] [Ordre] L'import d'une sélection ou d'un ordre depuis un fichier JSON fonctionne de nouveau, les composants de l'ordre absents de la sélection sont ignorés.
- [Installation] La langue d'installation des mods suit tout l'ordre de priorité défini par l'utilisateur.
- [Installation] Les portraits des mods non-WeiDU sont copiés dans le dossier des portraits (dossier utilisateur pour les versions EE), et non plus dans override.

## 1.0.0-beta

### Nouveautés

- [Général] Choix de la langue de l'interface au premier lancement.
- [Mode simplifié] Mode d'installation **Simplifié** à partir d'un WeiDU.log par jeu, avec un résumé des problèmes détectés avant de lancer l'installation et tout le processus peut se faire en un seul clic.
- [Sélection] Ajout au catalogue des mods manquants qui seraient déjà décompressés dans le dossier du jeu.
- [Sélection] Garder ce composant : recherche d'une combinaison compatible pour résoudre un conflit de sélection.
- [Sélection] Rapport détaillé à l'import d'une sélection.
- [Sélection] Nouvelle règle "Information" pour les composants qui s'adaptent à la présence d'un autre mod.
- [Ordre] Commandes de déplacement sur la page d'ordre : monter, descendre, tout en haut, tout en bas, placer avant ou après une ligne.
- [Ordre] Correction des conflits d'ordre en un clic depuis le panneau des conflits.
- [Téléchargement] Progression, vitesse et temps restant de chaque téléchargement.
- [Téléchargement] Association d'une archive téléchargée à la main, et acceptation d'une archive différente du catalogue.
- [Installation] Prise en charge des mods non-WeiDU, désinstallables comme les autres.
- [Installation] Notification système quand l'installation attend une décision ou se termine.
- [Installation] Tableau des composants sur la page Installation, avec statut, durée et nombre de tentatives.
- [Installation] Désinstallation, mise à l'écart ou remise en attente d'un composant pendant l'installation.
- [Installation] Bouton "Lancer le jeu" en fin d'installation.

### Améliorations

- [Général] Mise à jour du catalogue au démarrage sans bloquer l'interface, et possibilité de la passer.
- [Général] Taux de traduction affiché pour les langues partiellement traduites.
- [Général] Confirmation avant de quitter pendant une tâche en cours.
- [Général] Enregistrement de la progression sécurisé.
- [Général] Optimisation des performances.
- [Configuration] Contrôle des dossiers du jeu, des téléchargements et des sauvegardes : ils ne peuvent plus se chevaucher.
- [Catalogue] Lecture des TP2 plus fidèle, y compris des fichiers inclus.
- [Catalogue] Prise en compte des règles déclarées dans le TP2 et le fichier INI des mods.
- [Sélection] Panneau des catégories repliable, recherche surlignée, filtre multi-auteurs sur la page de sélection.
- [Ordre] Lignes numérotées, défilement automatique au glisser-déposer, conflits plus lisibles, dépendances circulaires signalées sur la page d'ordre.
- [Téléchargement] Vérification automatique des archives présentes.
- [Téléchargement] Reprise des téléchargements interrompus et nouvelles tentatives automatiques.
- [Téléchargement] [Extraction] Messages d'erreur de téléchargement et d'extraction plus explicites.
- [Extraction] Contrôle du contenu des archives avant toute écriture.
- [Extraction] Extraction des archives imbriquées.
- [Extraction] Vérification des composants prévus après l'extraction.
- [Installation] Installation reprenable à tout moment, même après la fermeture de l'application.
- [Installation] État des composants établi à partir de WeiDU.log, du DEBUG et du code de retour de WeiDU, en cas de doute, la décision est demandée à l'utilisateur.
- [Installation] Erreurs et avertissements de WeiDU rattachés au composant concerné.
- [Sauvegardes] Sauvegardes vérifiées à la création et à la restauration.
- [Sauvegardes] Nom et notes d'une sauvegarde saisis dès sa création.
- [Sauvegardes] Reprise d'une restauration interrompue au démarrage suivant.
- [Linux] Meilleure détection de WeiDU, de 7-Zip et des programmes des mods.

### Corrections

- [Général] Corrections de divers bugs.
- [Téléchargement] Une page web renvoyée à la place d'une archive n'est plus enregistrée comme archive.
- [Installation] L'arrêt d'une installation interrompt aussi les programmes lancés par WeiDU.
- [Linux] Fichiers des mods retrouvés quelle que soit la casse de leur nom.
- [Linux] Droits d'exécution rétablis après extraction.
