"""Assemble the isolated fixture acceptance kit from the two local Docker images."""
import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path


SERVICE = Path(__file__).resolve().parents[1]
SAMPLES = ("多源数据融合威胁评估请求示例.json", "作战要素请求示例.json")


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def image_id(ref):
    return subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", ref], text=True
    ).strip()


def assemble(model, destination, agent, broker):
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".fixture-kit-") as tmp:
        root = Path(tmp) / "kit"
        app = root / "agent-service"
        for name in ("threat_agent", "datasets", "tests"):
            for src in sorted((SERVICE / name).glob("*.py")):
                target = app / src.relative_to(SERVICE)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)
        for name in ("Dockerfile", "pyproject.toml", "scripts/local_model_smoke.py",
                     "acceptance/kafka_fixture_check.py", "acceptance/replay.ps1"):
            target = app / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SERVICE / name, target)
        for name in SAMPLES:
            target = root / "docs" / "接口示例" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SERVICE.parent / "docs" / "接口示例" / name, target)
        shutil.copyfile(SERVICE / "acceptance/offline-run.ps1", root / "offline-run.ps1")
        shutil.copyfile(SERVICE / "acceptance/离线交接.md", root / "README.md")
        shutil.copyfile(model, root / "model.gguf")
        ids = {"agent": image_id(agent), "broker": image_id(broker)}
        subprocess.run(["docker", "image", "save", "-o", str(root / "images.tar"),
                        ids["agent"], ids["broker"]], check=True)
        files = {p.relative_to(root).as_posix(): digest(p)
                 for p in sorted(root.rglob("*")) if p.is_file()}
        (root / "manifest.json").write_text(json.dumps(
            {"version": 1, "model_filename": model.name, "images": ids, "files": files},
            ensure_ascii=False, indent=2), encoding="utf-8")
        root.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--agent", default="agent-fixture-smoke:offline-acceptance")
    parser.add_argument("--broker", default="apache/kafka:3.9.1")
    args = parser.parse_args()
    assemble(args.model.resolve(strict=True), args.destination.resolve(), args.agent, args.broker)
