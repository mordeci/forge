# forge-ansible
Ansible Forge to deploy infrastructure

# Configuration Ansible
Le repo est sur `/mnt/z` (dossier accessible en écriture à tous) : Ansible y ignore `ansible.cfg`.
Le désigner explicitement, une fois pour toutes, dans `~/.bashrc` :
```bash
export ANSIBLE_CONFIG=/mnt/z/forge/ansible/ansible.cfg
```

# Installation des dépendances
Installer poetry:
```bash
pipx install --python python3.13 poetry
```

Installer extension ansible:
```bash
poetry run ansible-galaxy collection install community.general
```

# List proxmox inventory
```bash
poetry run ansible-inventory -i inventories/inventory.proxmox.yaml --vars --graph --ask-vault-pass
```

# Serveurs Proxmox
Deux serveurs Proxmox indépendants sont déclarés, chacun avec ses deux inventaires dynamiques (LXC et VM) :

| Serveur | API | Inventaires |
|---|---|---|
| principal | 192.168.1.70:8006 | `inventory_lxc.proxmox.yaml`, `inventory_qemu.proxmox.yaml` |
| gaming | 192.168.1.125:8006 | `inventory_lxc.gaming.proxmox.yaml`, `inventory_qemu.gaming.proxmox.yaml` |

Les identifiants API des deux serveurs sont dans le même vault `inventories/group_vars/all/proxmox.yaml`.

## Ajouter le token lecture seule sur le serveur gaming
Sur le shell du Proxmox 192.168.1.125 :
```bash
pveum user add ansible@pve --comment "Ansible dynamic inventory"
pveum acl modify / --users ansible@pve --roles PVEAuditor
pveum user token add ansible@pve inventory --privsep 0
```
Puis ajouter ces clés dans le vault (`poetry run ansible-vault edit inventories/group_vars/all/proxmox.yaml`) :
```yaml
proxmox_gaming_readonly_url: https://192.168.1.125:8006
proxmox_gaming_readonly_user: ansible@pve
proxmox_gaming_readonly_token_id: inventory
proxmox_gaming_readonly_token_secret: <secret affiché par pveum>
```

# Configuration de base des VMs cloud-init
Le playbook `base.yml` configure les VMs clonées depuis le template Debian 13 cloud-init :
mise à jour, paquets de base, qemu-guest-agent, fuseau horaire, mises à jour de sécurité automatiques, TRIM, durcissement SSH (clé uniquement, root compris).

Il cible les VMs **démarrées** portant le tag Proxmox `base` (groupe `group_base`), sur les deux serveurs.
Mettre le tag `base` sur le template : chaque clone en hérite.

Prérequis sur la VM : IP fixe dans l'onglet Cloud-Init (`ipconfig0`), utilisateur cloud-init avec ta clé SSH
(utilisateur SSH défini par serveur via `ansible_user` dans `inventories/group_vars/proxmox_<nœud>_qemu.yaml` :
`machiki` sur gaming, `root` sur le principal).
Le login root est autorisé par clé uniquement sur toutes les VMs (`base_ssh_permit_root_login: no` pour l'interdire).

```bash
# Toutes les VMs "base" démarrées
poetry run ansible-playbook base.yml
# Une seule VM
poetry run ansible-playbook base.yml --limit enshrouded
```
Si une VM est recréée avec la même IP, supprimer l'ancienne empreinte SSH : `ssh-keygen -R <ip>`.

# Configuration de base des conteneurs LXC
Le playbook `base_lxc.yml` applique le même rôle `base` aux conteneurs LXC **démarrés** : mise à jour complète, mises à
jour de sécurité automatiques, fuseau horaire, SSH par clé uniquement.

Il traite un conteneur à la fois (bot, PKI, HAProxy, DNS, puis les éventuels nouveaux). Il vérifie que les services qui
tournaient avant tournent encore, et s'arrête au premier problème sans toucher aux suivants. HAProxy et le DNS sont
coupés quelques secondes pendant leur mise à jour.

Avant de le lancer, vérifier qu'une sauvegarde récente existe : [docs/proxmox-vzdump.md](../docs/proxmox-vzdump.md).
```bash
# Essai à blanc
poetry run ansible-playbook base_lxc.yml --check --diff
# Un seul conteneur
poetry run ansible-playbook base_lxc.yml --limit powerbot.guerande.local.net
# Tous
poetry run ansible-playbook base_lxc.yml
```

# Docker sur les VMs cloud-init
Le playbook `docker.yml` installe Docker (dépôt officiel, plugin compose) sur les VMs **démarrées** portant
les tags Proxmox `base` **et** `docker`. Lancer `base.yml` avant.
L'utilisateur SSH (`ansible_user`) est ajouté au groupe `docker`.

```bash
poetry run ansible-playbook docker.yml
poetry run ansible-playbook docker.yml --limit enshrouded
```

# Serveurs de jeu (Docker compose, sans unité systemd)
Chaque jeu a son rôle et son playbook, qui installe aussi Docker. La stack est lancée par le module
`community.docker.docker_compose_v2` (ne recrée que ce qui a changé), et redémarre au boot grâce à
`restart: unless-stopped`. Les fichiers sont dans `/opt/<jeu>` sur la VM (`docker compose ps` / `logs -f` depuis ce dossier).

## Enshrouded
VM taguée `enshrouded` (+ `base`). Image `sknnr/enshrouded-dedicated-server` (Proton), le jeu est mis à jour
par steamcmd à chaque démarrage du conteneur. La configuration (`enshrouded_server.json`) est générée par Ansible
depuis les variables `enshrouded_*` (voir `roles/enshrouded/defaults/main.yml`), la sauvegarde est dans `/opt/enshrouded/savegame`.

Les mots de passe sont dans un vault dédié (identité `enshrouded`), à créer une fois :
```bash
openssl rand -base64 32 > ~/.ansible_vault_credentials/.ansible_vault_enshrouded.pass && chmod 600 ~/.ansible_vault_credentials/.ansible_vault_enshrouded.pass
```
Ajouter `enshrouded@~/.ansible_vault_credentials/.ansible_vault_enshrouded.pass` à `vault_identity_list` dans `ansible.cfg`, puis :
```bash
mkdir -p inventories/group_vars/group_enshrouded
poetry run ansible-vault create inventories/group_vars/group_enshrouded/vault.yml --encrypt-vault-id enshrouded
```
```yaml
enshrouded_admin_password: <mot de passe admin>
enshrouded_friend_password: <mot de passe joueurs>
```
```bash
poetry run ansible-playbook enshrouded.yml
```
Ports à rediriger sur la box vers la VM : `15637/udp` (et `27015/udp`).

Sauvegarde du monde : archive toutes les heures, récupérée par le Proxmox principal (48 archives gardées), playbook
`backup.yml`. Mise en place et restauration : [roles/savegame_backup/README.md](roles/savegame_backup/README.md).

## Assetto Corsa (AssettoServer, freeroam)
Guide complet (installation PC, mods, preset Shutoko, trafic, admin) : [roles/assetto/README.md](roles/assetto/README.md).

VM taguée `assetto` (+ `base`). Image `compujuckel/assettoserver:0.0.54`.
La configuration est versionnée dans le rôle (`roles/assetto/files/cfg/`, `templates/cfg/server_cfg.ini.j2`),
les mots de passe dans le vault `inventories/group_vars/group_assetto/vault.yml` (identité `assetto`).
Le contenu du jeu (`content/`, `system/`, issus du **Pack** de Content Manager) reste hors de git, dans `~/assetto-preset`
côté WSL (ou surcharger `assetto_content_dir`).

Le playbook envoie le contenu (rsync, sans suppression), dépose la configuration et recrée le conteneur si besoin :
```bash
poetry run ansible-playbook assetto.yml
```
Le conteneur est en réseau `host` : les ports sont ceux de `server_cfg.ini`. Ports à rediriger par défaut :
`9600/tcp`, `9600/udp`, `8081/tcp`.

## BeamNG.drive (BeamMP, freeroam)
VM taguée `beammp` (+ `base`). Binaire officiel BeamMP-Server installé comme service systemd, AuthKey dans le vault
`inventories/group_vars/group_beammp/vault.yml`. Guide complet (PC des joueurs, AuthKey, réglages, mods, ports) :
[roles/beammp/README.md](roles/beammp/README.md).
```bash
poetry run ansible-playbook beammp.yml
```

# Sauvegarde des configurations (avant une mise à jour)
[scripts/backup_homelab.py](../scripts/backup_homelab.py) copie sur le PC ce que les playbooks ne savent pas recréer.
À lancer depuis WSL, à la racine du dépôt. `--check` vérifie les accès et les tailles sans rien arrêter ni copier :
```bash
python3 scripts/backup_homelab.py --check
```
```bash
python3 scripts/backup_homelab.py
```

| Cible | Contenu | Service arrêté pendant la copie |
|---|---|---|
| `pki` | Clés et base de l'autorité de certification | `step-ca` |
| `servarr` | Sonarr, Radarr, Prowlarr, Bazarr, Seerr, Pinchflat | `servarr` |
| `torrent` | qBittorrent | `torrent` |
| `jellyfin` | Jellyfin (sans le cache) | `media-server` |
| `proxmox` | `/etc` du Proxmox principal et sauvegardes de jeux | aucun |
| `vzdump` | Dernière sauvegarde complète de chaque conteneur LXC | aucun |

- Les archives vont dans `/mnt/e/backups/homelab/<date>/` (`--dest` pour changer), `--only servarr pki` limite les cibles.
- Un fichier `.partial` est une copie ratée : ne pas l'utiliser. Le script se termine alors par `INCOMPLET`.
- Les anciennes sauvegardes ne sont jamais supprimées : faire le ménage à la main.
- Les archives contiennent des clés privées et des clés API : ne jamais les partager ni les commiter.
- La cible `vzdump` demande la sauvegarde planifiée du Proxmox : [docs/proxmox-vzdump.md](../docs/proxmox-vzdump.md)
  (mise en place, test et restauration).
- **Non sauvegardés** : les médias (`/data`), les disques des VMs, le serveur gaming, les mots de passe des vaults Ansible
  (`~/.ansible_vault_credentials`, à garder dans un gestionnaire de mots de passe).

Restaurer une cible, ici `servarr` : arrêter le service, mettre l'ancien dossier de côté (ne pas extraire par-dessus,
une base SQLite pourrait être corrompue), extraire, relancer.
```bash
ssh root@192.168.1.204 'systemctl stop servarr && mv /opt/arr /opt/arr.old && mv /opt/pinchflat /opt/pinchflat.old'
```
```bash
ssh root@192.168.1.204 'tar -xzpf - --numeric-owner -C /' < /mnt/e/backups/homelab/<date>/servarr.tar.gz
```
```bash
ssh root@192.168.1.204 'systemctl start servarr'
```
Ne pas extraire l'archive `proxmox` telle quelle sur `/` : y reprendre les fichiers utiles un par un.

# Bot Discord : allumer / éteindre le serveur gaming
Bot Discord (conteneur LXC tagué `power_bot` sur le Proxmox principal) : Wake-on-LAN du serveur gaming, démarrage et
arrêt des jeux via l'API Proxmox. Mise en place (Discord, Wake-on-LAN, token Proxmox, LXC) :
[roles/power_bot/README.md](roles/power_bot/README.md).
```bash
poetry run ansible-playbook power_bot.yml
```

# Homepage (page d'accueil)
Page d'accueil de la stack `machikiflix` : https://homepage.machiki.fr, accessible uniquement depuis le réseau local.
La configuration est versionnée dans `roles/machikiflix/files/homepage/` ; un fichier modifié à la main sur le serveur
est écrasé au prochain lancement du playbook.

Avant le premier lancement :

1. Créer les enregistrements DNS `homepage.machiki.fr` et `seerr.machiki.fr`, identiques à celui de `sonarr.machiki.fr`.
2. Ajouter les secrets des widgets dans le vault (le playbook s'arrête au début s'il en manque un) :
```bash
poetry run ansible-vault edit roles/machikiflix/vars/vault.yml
```
```yaml
machikiflix_jellyfin_api_key: <Tableau de bord > Clés API, créer une clé "homepage">
machikiflix_seerr_api_key: <à générer : openssl rand -hex 32>
machikiflix_sonarr_api_key: <Settings > General>
machikiflix_radarr_api_key: <Settings > General>
machikiflix_prowlarr_api_key: <Settings > General>
machikiflix_bazarr_api_key: <Settings > General>
machikiflix_qbittorrent_api_key: <Options > WebUI > Authentication > API Key>
machikiflix_traefik_dashboard_password: <mot de passe de l'utilisateur machiki du dashboard Traefik>
```
```bash
poetry run ansible-playbook machikiflix.yml
```

# Surveillance (Uptime Kuma et Beszel)
| Outil | Adresse | Répond à |
|---|---|---|
| Uptime Kuma | https://kuma.machiki.fr (utilisateur `machiki`) | « Est-ce que le service répond ? » |
| Beszel | https://beszel.machiki.fr (`admin@machiki.fr`) | « Est-ce que la machine va bien ? » (processeur, mémoire, disque, services) |

Les deux préviennent sur Discord. Ils tournent sur la VM machikiflix : si le serveur est éteint, ils ne peuvent prévenir
personne.

Avant le premier déploiement, remplir les deux mots de passe (lettres et chiffres, 10 caractères au moins) et l'adresse du
webhook Discord (Paramètres du serveur > Intégrations > Webhooks) :
```bash
poetry run ansible-vault edit roles/monitoring/vars/vault.yml
```
Les noms `kuma` et `beszel` sont dans la zone DNS publique de `machiki.fr`, comme ceux des autres sites. Déployer la
surveillance, puis les liens de la page d'accueil :
```bash
poetry run ansible-playbook monitoring.yml
```
```bash
poetry run ansible-playbook machikiflix.yml
```

Les sondes, les machines et les seuils d'alerte se règlent dans `roles/monitoring/defaults/main.yml`, puis relancer
`monitoring.yml` (en entier, sans `--limit`) :
- **Kuma** : une sonde ajoutée à la main dans l'interface est conservée. Une sonde retirée du fichier est à supprimer à la main.
- **Beszel** : une machine ajoutée à la main est supprimée au redémarrage, seul le fichier compte.
- Les mots de passe ne servent qu'à la création des comptes. Pour en changer : dans l'interface, puis dans le vault.

L'agent Beszel du serveur Proxmox s'installe à la main : [docs/beszel-proxmox.md](../docs/beszel-proxmox.md).

# Seerr (découvrir et demander des films et séries)
https://seerr.machiki.fr, dans la stack `servarr`. Au premier lancement, l'assistant demande :

| Service | Adresse | Réglages |
|---|---|---|
| Jellyfin | `http://jellyfin:8096` | se connecter avec un compte administrateur, URL externe `https://machikiflix.machiki.fr` |
| Radarr | `radarr`, port `7878` | clé API, profil de qualité, dossier racine, « serveur par défaut » |
| Sonarr | `sonarr`, port `8989` | clé API, profil de qualité, dossier racine, « serveur par défaut » |

Les membres de la famille se connectent avec leur compte Jellyfin. Pour qu'une demande parte sans validation, leur donner
la permission d'approbation automatique (Utilisateurs).

# Edit a secret vault
```bash
poetry run ansible-vault edit inventories/group_vars/all/proxmox.yaml
```
# Create a vault id
```bash
poetry run ansible-vault create vault.yml --encrypt-vault-id vault_id
```

# Edit a vault id
```bash
poetry run ansible-vault edit vault.yml --vault-id pki@~/.ansible_vault_credentials/.ansible_vault_pki.pass
```
The identity need to be added to the ansible.cfg to automate password resolution

```ini
[defaults]
vault_identity_list = pki@~/.ansible_vault_credentials/.ansible_vault_pki.pass
```

# Decrypting a crt
```bash
openssl x509 -in /tmp/ansible.jwp4vv5y/cert.crt -text -noout
```

# Mot de passe du dashboard Traefik
Utilisateur `machiki`. Le mot de passe est dans le vault (`machikiflix_traefik_dashboard_password`), Homepage s'en sert
aussi. Ansible en génère l'empreinte sur le serveur. Pour le changer, modifier cette ligne puis relancer le playbook :
```bash
poetry run ansible-vault edit roles/machikiflix/vars/vault.yml
```
```bash
poetry run ansible-playbook machikiflix.yml
```

# Connect to qbittorrent via curl
```bash
curl -v -i -X POST -d "username=login&password=password" "https:/qbittorrent.machiki.fr:444/api/v2/auth/login"
```
