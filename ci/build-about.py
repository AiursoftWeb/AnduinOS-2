"""Build the pinned upstream About package for CI from its packaging recipe."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

source, licence, output = map(lambda x: Path(x).resolve(), sys.argv[1:])
project = ET.parse(source / 'anduinos-about.aosproj').getroot()
assert project.findtext('./PropertyGroup/PackageName') == 'anduinos-about'
assert project.findtext('./PropertyGroup/PackageVersion') == '2.1.0-1+$(SuiteShortName)'
assert not list(project.iter('AppStreamApplication'))
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for kind in ('IncludeFile', 'IncludeScript', 'IncludeFolder'):
        for entry in project.iter(kind):
            src = source / entry.attrib['Include']
            dst = root / entry.attrib['Target'].lstrip('/')
            if kind == 'IncludeFolder':
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                dst.chmod(0o755 if kind == 'IncludeScript' else 0o644)
    shutil.copyfile(licence, root / 'usr/share/doc/anduinos-about/copyright')
    dependencies = ', '.join(x.attrib['Include'] for x in project.iter('Dependency'))
    (root / 'DEBIAN').mkdir()
    (root / 'DEBIAN/control').write_text('Package: anduinos-about\nVersion: 2.1.0-1+resolute\nArchitecture: all\nMaintainer: AnduinOS Team <anduin@aiursoft.com>\nSection: admin\nPriority: optional\nDescription: AnduinOS version viewer and shared licensing toolkit\nDepends: ' + dependencies + '\n')
    subprocess.run(['dpkg-deb', '--root-owner-group', '--build', root, output], check=True)
