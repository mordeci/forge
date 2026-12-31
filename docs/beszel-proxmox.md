# Agent Beszel sur le serveur Proxmox

L'agent envoie à Beszel le processeur, la mémoire, les disques et la température du serveur. À faire une fois
`monitoring.yml` déployé, dans le shell du serveur Proxmox (en root).

## 1. Récupérer la clé publique de Beszel

Elle autorise ton Beszel, et lui seul, à lire les mesures. Sur https://beszel.machiki.fr : **Add System**, copier le champ
**Public Key**, puis fermer la fenêtre sans enregistrer.

## 2. Télécharger et vérifier l'agent

Même version que dans `ansible/roles/beszel_agent/defaults/main.yml`.

```bash
wget -P /root https://github.com/henrygd/beszel/releases/download/v0.22.0/beszel-agent_0.22.0_linux_amd64.deb
```
```bash
echo "7dad104310f55f2a0ed1659778dc22b70112614e07d20ae9aab1190df9d80158  /root/beszel-agent_0.22.0_linux_amd64.deb" | sha256sum -c
```
La réponse doit finir par `OK` (ou `Réussi`). Sinon, ne pas installer.

## 3. Installer

```bash
apt install /root/beszel-agent_0.22.0_linux_amd64.deb
```
L'installation demande la clé : coller celle de l'étape 1. Vérifier ensuite que le service est `active` :
```bash
systemctl is-active beszel-agent
```

## 4. Ajouter le serveur dans Beszel

Dans `ansible/roles/monitoring/defaults/main.yml`, remplacer `monitoring_beszel_extra_systems: []` par :
```yaml
monitoring_beszel_extra_systems:
  - name: proxmox
    host: 192.168.1.70
```
puis relancer `monitoring.yml`. Le serveur apparaît en vert dans Beszel, avec les mêmes alertes que les autres machines.

## Retirer l'agent

```bash
apt purge beszel-agent
```
