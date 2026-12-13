#!/bin/bash
# Bygger CelStudio-Installer.zip med automatisk stigende version (så Mac'en altid opdaterer koden)
set -e
cd "$(dirname "$0")"
VER="${1:-$(date +%Y.%m.%d-%H%M)}"
A=pkg/CelStudio.app/Contents
rsync -a --delete --exclude .git --exclude __pycache__ --exclude .venv --exclude frames_rife --exclude '*.pyc' --exclude start-mac.command --exclude tests/qa_rife_alpha_halo.png /home/antigravity/celstudio/ $A/Resources/celstudio/
echo "$VER" > $A/Resources/celstudio/.appversion
sed -i "s#<key>CFBundleVersion</key><string>[^<]*#<key>CFBundleVersion</key><string>$VER#" $A/Info.plist
python3 - <<PY
import zipfile,os
os.chdir('pkg'); z=zipfile.ZipFile('/home/antigravity/CelStudio-Installer.zip','w',zipfile.ZIP_DEFLATED)
for d,ds,fs in os.walk('.'):
    ds[:]=[x for x in ds if x!='__pycache__']
    for f in fs:
        if f.endswith('.pyc'):continue
        p=os.path.join(d,f);i=zipfile.ZipInfo.from_file(p,os.path.join('CelStudio',os.path.relpath(p,'.')));i.compress_type=8
        i.external_attr=((0o100755 if f.endswith('.command') or f in('CelStudio','server.py','mcp_server.py') else 0o100644)<<16)
        z.writestr(i,open(p,'rb').read())
PY
echo "Bygget version $VER"

# --- Opdateringspakke (kun kode, aldrig brugerdata) ---
python3 - <<PY
import zipfile,os
root='/home/antigravity/celstudio'
z=zipfile.ZipFile('/home/antigravity/celstudio-update.zip','w',zipfile.ZIP_DEFLATED)
for d,ds,fs in os.walk(root):
    ds[:]=[x for x in ds if x not in('__pycache__','.venv','frames_rife','.git','library','scenes','films')]
    for f in fs:
        if f.endswith('.pyc') or f=='start-mac.command' or f=='.appversion':continue
        p=os.path.join(d,f);i=zipfile.ZipInfo.from_file(p,os.path.relpath(p,root));i.compress_type=8
        i.external_attr=((0o100755 if f.endswith('.command') or f in('server.py','mcp_server.py') else 0o100644)<<16)
        z.writestr(i,open(p,'rb').read())
zi=zipfile.ZipInfo('.appversion');zi.external_attr=0o100644<<16;z.writestr(zi,"$VER\n")
PY
mv /home/antigravity/celstudio-update.zip /home/antigravity/celstudio-update.zip.tmp && mv /home/antigravity/celstudio-update.zip.tmp /home/antigravity/celstudio-update.zip
echo "Opdateringspakke klar: /home/antigravity/celstudio-update.zip"
