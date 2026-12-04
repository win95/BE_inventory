#!/usr/bin/env python3
"""Regenerate block realm embed trong k8s/keycloak.yaml tu
keycloak/realm-awing.json (ban COPY cua FE repo — FE la nguon that).

Chay tu repo root:
    python3 k8s/gen_keycloak_realm.py
Sau do render lai bundle:
    python3 k8s/render.py        # k8s/all-prod.yaml / all-staging.yaml

Logic: doc k8s/keycloak.yaml, tim document ConfigMap `keycloak-realm`,
thay toan bo block scalar duoi key `realm-awing.json:` bang noi dung
keycloak/realm-awing.json (thut 4 space, giu nguyen dinh dang goc cua
file JSON). Khong sua tay block scalar trong keycloak.yaml.
Sau khi thay: verify block moi parse duoc JSON va khop file goc.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REALM = ROOT / "keycloak" / "realm-awing.json"
OUT = ROOT / "k8s" / "keycloak.yaml"


def main() -> None:
    realm_text = REALM.read_text(encoding="utf-8")
    json.loads(realm_text)  # fail neu file goc khong phai JSON hop le
    lines = OUT.read_text(encoding="utf-8").splitlines(keepends=True)

    # Tim dong `  realm-awing.json: |` trong ConfigMap keycloak-realm.
    start = next(
        (i for i, ln in enumerate(lines) if ln.rstrip("\n") == "  realm-awing.json: |"),
        None,
    )
    if start is None:
        raise SystemExit(f"{OUT}: khong tim thay key 'realm-awing.json: |'.")
    # Block ket thuc truoc dong `---` (document separator) hoac het file.
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].rstrip("\n") == "---"),
        len(lines),
    )
    new_block = "".join(f"    {ln}\n" for ln in realm_text.splitlines())
    lines[start + 1 : end] = [new_block] if new_block else []
    OUT.write_text("".join(lines), encoding="utf-8")

    # Verify: tim lai block moi (so dong co the doi), dedent va so JSON.
    after = OUT.read_text(encoding="utf-8").splitlines(keepends=True)
    start2 = next(
        (i for i, ln in enumerate(after) if ln.rstrip("\n") == "  realm-awing.json: |"),
        None,
    )
    end2 = next(
        (i for i in range(start2 + 1, len(after)) if after[i].rstrip("\n") == "---"),
        len(after),
    )
    reparsed = "".join(ln.removeprefix("    ") for ln in after[start2 + 1 : end2])
    if json.loads(reparsed) != json.loads(realm_text):
        raise SystemExit("verify FAIL: block realm moi khong khop file goc.")
    print(f"wrote {OUT} (realm block regenerated tu {REALM})")


if __name__ == "__main__":
    main()
