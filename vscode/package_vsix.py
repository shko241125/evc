"""Build the .vsix without any Node tooling.

    python3 vscode/package_vsix.py

A .vsix is a zip in Open Packaging Conventions layout: a content-types file, a
manifest, and the extension's files under extension/. This extension has no
dependencies and no build step, so that is all there is to it.
"""
import json
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
FILES = ["package.json", "extension.js", "README.md"]

CONTENT_TYPES = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension=".json" ContentType="application/json"/>
<Default Extension=".js" ContentType="application/javascript"/>
<Default Extension=".md" ContentType="text/markdown"/>
<Default Extension=".vsixmanifest" ContentType="text/xml"/>
</Types>
"""

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
<Metadata>
<Identity Language="en-US" Id="{name}" Version="{version}" Publisher="{publisher}"/>
<DisplayName>{display}</DisplayName>
<Description xml:space="preserve">{description}</Description>
<Categories>{categories}</Categories>
<Properties>
<Property Id="Microsoft.VisualStudio.Code.Engine" Value="{engine}"/>
<Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="workspace"/>
</Properties>
</Metadata>
<Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
<Dependencies/>
<Assets>
<Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
<Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
</Assets>
</PackageManifest>
"""


def main():
    pkg = json.loads((HERE / "package.json").read_text())
    out = HERE / f"{pkg['name']}-{pkg['version']}.vsix"
    manifest = MANIFEST.format(
        name=escape(pkg["name"]), version=escape(pkg["version"]), publisher=escape(pkg["publisher"]),
        display=escape(pkg["displayName"]), description=escape(pkg["description"]),
        categories=escape(",".join(pkg.get("categories", []))), engine=escape(pkg["engines"]["vscode"]))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("extension.vsixmanifest", manifest)
        for name in FILES:
            z.write(HERE / name, f"extension/{name}")
    print(f"built {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
