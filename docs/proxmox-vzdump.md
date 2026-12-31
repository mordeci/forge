# Sauvegarde des conteneurs LXC (vzdump)

Chaque nuit, le Proxmox principal (192.168.1.70) sauvegarde ses conteneurs LXC en entier : système, paquets et
configuration. Un conteneur cassé (mise à jour ratée, disque plein, erreur de manipulation) se restaure en une commande.

Cette mise en place se fait **à la main**, une seule fois : elle touche au stockage de l'hyperviseur.

| Choix | Valeur | Pourquoi |
|---|---|---|
| Emplacement | volume de 50 Go sur le NVMe, monté sur `/srv/vzdump` | Les LXC sont sur le SSD SATA (`local-lvm`), comme le stockage `local` : si ce SSD meurt, il ne faut pas perdre les sauvegardes avec |
| Quand | toutes les nuits à 3 h 30 | Personne n'utilise les services ; les conteneurs restent allumés (mode `snapshot`) |
| Conservation | 7 quotidiennes et 4 hebdomadaires | Permet de revenir avant un problème remarqué tardivement |
| Périmètre | tout, sauf la VM `101` (machikiflix) et le template `9000` | Un nouveau conteneur est sauvegardé sans y penser. Le disque de machikiflix contient les médias (plus de 300 Go) : ses configurations sont copiées par `scripts/backup_homelab.py` |

**Ce que cela ne couvre pas** : la panne du serveur entier. D'où la copie sur le PC, à l'étape 5.

Les commandes se lancent en root sur le Proxmox : interface web, nœud **proxmox**, **Shell**.

---

## 1. Vérifier le point de départ

```bash
lvs nvme
```
Le pool `nvme` doit être loin d'être plein (`Data%`) et aucun volume ne doit déjà s'appeler `vzdump`.

## 2. Créer le volume

Un volume *thin* ne réserve rien : il n'occupe sur le NVMe que ce qui est réellement écrit, avec 50 Go au maximum.
Cette limite empêche les sauvegardes de prendre la place des machines.

```bash
lvcreate --thin --virtualsize 50G --name vzdump nvme/nvme
```
`nvme/nvme` = groupe de volumes `nvme`, pool `nvme`. LVM peut avertir que l'extension automatique du pool n'est pas
activée : c'est attendu, le total des volumes reste inférieur à la taille du pool.

Le formater. **Vérifier le chemin avant de valider** : `mkfs` efface ce qu'on lui désigne.
```bash
mkfs.ext4 -L vzdump /dev/nvme/vzdump
```

Le monter, maintenant et à chaque démarrage :
```bash
mkdir -p /srv/vzdump
```
```bash
echo '/dev/nvme/vzdump /srv/vzdump ext4 defaults,nofail,discard 0 2' >> /etc/fstab
```
```bash
systemctl daemon-reload && mount /srv/vzdump
```
- `nofail` : si ce volume a un problème, le Proxmox démarre quand même.
- `discard` : l'espace des sauvegardes supprimées est rendu au pool.

Vérifier : la commande doit afficher `/dev/mapper/nvme-vzdump`, en `ext4`.
```bash
findmnt /srv/vzdump
```

## 3. Le déclarer comme stockage de sauvegarde

```bash
pvesm add dir vzdump --path /srv/vzdump --content backup --is_mountpoint yes --prune-backups keep-daily=7,keep-weekly=4
```
- `--content backup` : ce stockage n'accepte que des sauvegardes.
- `--is_mountpoint yes` : si le volume n'est pas monté, Proxmox refuse d'écrire. Sans cela, il remplirait en silence le
  disque système.
- `--prune-backups` : les sauvegardes en trop sont supprimées après chaque nouvelle sauvegarde.

Vérifier : `vzdump` doit être `active`, avec environ 49 Go au total.
```bash
pvesm status
```

## 4. Planifier la sauvegarde

Dans l'interface web : **Datacenter → Backup → Add**.

| Champ | Valeur |
|---|---|
| Storage | `vzdump` |
| Schedule | `03:30` |
| Selection mode | **Exclude selected VMs**, puis cocher `101` et `9000` |
| Compression | `ZSTD` |
| Mode | `Snapshot` |
| Onglet **Retention** | laisser vide : c'est celle du stockage qui s'applique |
| Onglet **Advanced** → Repeat missed | coché : une sauvegarde manquée (serveur éteint) est faite au démarrage suivant |

Équivalent en ligne de commande (faire l'un **ou** l'autre) :
```bash
pvesh create /cluster/backup --id lxc-nightly --schedule 03:30 --storage vzdump --all 1 --exclude 101,9000 --mode snapshot --compress zstd --repeat-missed 1 --notes-template '{{guestname}}'
```

Lancer une première sauvegarde sans attendre la nuit : sélectionner la ligne, puis **Run now**. Compter quelques minutes.
Chaque conteneur doit finir par `Finished Backup of VM ...`, et la tâche par `TASK OK`. Contrôle :
```bash
pvesm list vzdump
```

## 5. Copier les sauvegardes sur le PC

`scripts/backup_homelab.py` copie la sauvegarde la plus récente de chaque conteneur. Depuis WSL, à la racine du dépôt :
```bash
python3 scripts/backup_homelab.py --only vzdump
```
Ces archives contiennent les clés de l'autorité de certification et les secrets du bot : ne jamais les partager.

## 6. Tester une restauration

Une sauvegarde jamais restaurée n'est pas une sauvegarde sûre. Ce test crée un conteneur `999` à partir de celui du bot
(`104`), sans toucher à l'original. Prendre le nom exact de l'archive dans `pvesm list vzdump` :
```bash
pct restore 999 vzdump:backup/vzdump-lxc-104-<date>.tar.zst --storage local-lvm --unprivileged 1 --unique 1
```
**Ne pas démarrer le conteneur 999** : il a la même adresse IP que l'original. Regarder seulement son contenu :
```bash
pct mount 999 && ls /var/lib/lxc/999/rootfs/opt/power-bot; pct unmount 999
```
Le supprimer aussitôt (il démarrerait avec le Proxmox) :
```bash
pct destroy 999
```

---

## Restaurer pour de vrai

Exemple avec HAProxy (`100`). Tout ce qui a changé dans le conteneur depuis la sauvegarde est perdu.
```bash
pct stop 100
```
```bash
pct restore 100 vzdump:backup/vzdump-lxc-100-<date>.tar.zst --storage local-lvm --unprivileged 1 --force 1
```
```bash
pct start 100
```
`--force 1` autorise le remplacement du conteneur existant. Même chose dans l'interface web : conteneur → **Backup** →
choisir l'archive → **Restore**.

Si l'archive n'est plus que sur le PC, l'extraire puis la copier dans `/srv/vzdump/dump/` :
```bash
tar -xzf /mnt/e/backups/homelab/<date>/vzdump.tar.gz -C /tmp && scp /tmp/srv/vzdump/dump/vzdump-lxc-100-*.tar.zst root@192.168.1.70:/srv/vzdump/dump/
```

## Revenir en arrière

Pour tout retirer, **sauvegardes comprises** : supprimer la tâche (Datacenter → Backup), puis
```bash
pvesm remove vzdump && umount /srv/vzdump
```
supprimer la ligne `/srv/vzdump` de `/etc/fstab`, et enfin :
```bash
lvremove nvme/vzdump
```
