"""Stage only the files required by the standalone distribution."""
import json
from pathlib import Path
import subprocess as sp
import sys
from zipfile import ZipFile, ZIP_DEFLATED

build = Path(sys.argv[1]).resolve()
archive = Path(sys.argv[2]).resolve()
archive.parent.mkdir(parents=True, exist_ok=True)
licenses = []
def include(name, path):
    licenses.append(name + "\n" + path.read_text(errors="replace"))

pkgs = json.loads(sp.check_output(["cargo", "metadata", "--locked", "--offline",
    "--manifest-path", "runtime/Cargo.toml", "--filter-platform", "aarch64-apple-darwin",
    "--format-version", "1"]))["packages"]
for pkg in pkgs:
    if not pkg["source"]:
        continue
    root = Path(pkg["manifest_path"]).parent
    title = f"{pkg['name']} {pkg['version']} ({pkg['license']})"
    paths = [f for f in sorted(root.glob("LICENSE*")) + sorted(root.glob("NOTICE*")) if f.is_file()]
    if pkg["name"] == "aws-lc-sys":
        paths.append(root/"aws-lc/LICENSE")
    if not paths:
        assert "Apache-2.0" in pkg["license"]
        paths = [Path("LICENSE")]
    for f in paths:
        include(title, f)
for path in ["LICENSE","licenses/LICENSE-jsonhpp","vendor/cpp-httplib/LICENSE",
             "vendor/hash/rotate-bits/LICENSE.md","vendor/hash/xxhash/LICENSE","vendor/hash/sha256/LICENSE"]:
    include("llama.cpp and dependencies: " + path, build/"source"/path)
with ZipFile(archive, "x", ZIP_DEFLATED) as z:
    for file in ["mutua-ring", "llama-server", "ggml-rpc-server"]:
        z.write(build/"bin"/file, "mutua/bin/"+file)
    z.write("scripts/mutua","mutua/bin/mutua")
    z.write("scripts/client.py","mutua/client.py")
    for f in sorted(Path("mutua").glob("*.py")):
        z.write(f,"mutua/"+str(f))
    for file in ["LICENSE","TWO-MACS.md","example.json","CHECKPOINTS.md"]:
        z.write(file,"mutua/"+file)
    z.writestr("mutua/THIRD-PARTY.txt","\n\n".join(licenses))
