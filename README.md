# Récup NTFS

Retrouve les fichiers supprimés d'un volume NTFS à partir de la MFT.
Python 3.10 ou plus, sans dépendance. Le disque analysé est ouvert en lecture seule.

## Lancer

```bash
python3 -m recup.web
```

Le navigateur s'ouvre tout seul (sinon, ouvrez l'adresse affichée).
Choisissez un disque dans la liste, ou « Parcourir… » pour prendre un dossier
d'un disque NTFS (les résultats sont alors limités à ce dossier) ou une image disque.

## Windows

L'outil doit tourner **sur le PC** dont on veut analyser les disques.
PyInstaller ne fabrique pas de `.exe` depuis un Mac : générez-le sous Windows.

1. Installez Python 3.10 ou plus, puis copiez ce dossier sur le PC.
2. Double-cliquez sur `construire_exe.bat` (connexion Internet nécessaire).
3. Copiez tout le dossier `dist\recup-ntfs` sur une clé USB et lancez `recup-ntfs.exe`
   (il demande les droits administrateur).

N'installez rien et ne générez rien sur le disque qui contient les fichiers perdus :
chaque écriture peut les détruire. Faites la génération sur un autre PC si besoin.

## Essayer sans risque

```bash
python3 tests/make_image.py demo.img
```

Puis analysez `demo.img` dans l'interface.

## Sources acceptées

| Source | Exemple | Droits |
|---|---|---|
| Image disque brute | `/chemin/disque.img` | aucun |
| macOS | `/dev/rdisk4s1` (`diskutil list`, puis `diskutil unmount`) | `sudo` |
| Linux | `/dev/sdb1` | `sudo` |
| Windows | `\\.\E:` | administrateur |

Récupérez toujours vers **un autre disque**. Le contrôle automatique de ce point
est impossible avec une image disque ou `\\.\PhysicalDriveN`.

## Analyse approfondie

Cochez « Analyse approfondie » pour chercher aussi dans l'espace libre les fichiers
dont l'entrée MFT a disparu : Office (docx, xlsx, pptx), PDF, JPEG, PNG, ZIP.
Ils apparaissent dans `_signatures/`.

## États

- **Bon** : les emplacements du fichier sont encore libres (probable, pas garanti).
- **Partiel** : une partie a été réutilisée ou sa description est incomplète.
- **Écrasé** : tout a été réutilisé.
- **Non géré** : fichier compressé ou chiffré par NTFS.

## Corbeille

Un fichier encore dans la Corbeille n'est pas supprimé : il n'apparaît pas, restaurez-le
depuis Windows. Une fois la Corbeille vidée, l'outil retrouve son nom et son dossier
d'origine quand l'information n'a pas été écrasée.

## Limites actuelles

- Analyse par signatures : fichiers d'un seul tenant uniquement, noms et dossiers perdus.
- Pas de volumes BitLocker.
- MFT validée sur une clé USB formatée par Windows ; signatures testées sur image synthétique.

## Tests

```bash
python3 -m unittest
```
