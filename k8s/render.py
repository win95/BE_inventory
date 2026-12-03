#!/usr/bin/env python3
"""Render k8s/ thanh 1 file duy nhat k8s/all.yaml (single-file deployment).

Doc dung:
    python3 k8s/render.py        # chay tu repo root, hoac
    python3 render.py            # chay tu trong k8s/

Doc doc:
  - Doc k8s/kustomization.yaml, lay dung thu tu `resources`.
  - BO QUA 3 file Secret TEMPLATE (secret.yaml, redis-secret.yaml,
    keycloak-secret.yaml): chi la placeholder CHANGE_ME_* — Secret that
    (`be-secret`, `redis-secret`, `keycloak-secret`) phai tao rieng bang
    `kubectl create secret` TRUOC khi apply (xem docs/docker-k8s.md §4.2).
  - BO QUA job-seed.yaml (neu gap): Job seed chi apply RIENG 1 lan
    (`kubectl apply -f k8s/job-seed.yaml`, xem docs/docker-k8s.md §4.4).
  - Namespace luon dung dau output (no da dung dau trong kustomization —
    giu thu tu goc, chi dam bao Namespace dau tien).
  - Moi document co kind khac `Namespace`, neu thieu `metadata.namespace`
    thi chen namespace tu kustomization (awing), neu da co thi giu nguyen.

KHONG sua tay k8s/all.yaml — sua manifest goc roi chay lai script nay.

Yeu cau truoc khi apply all.yaml:
  - cert-manager + ClusterIssuer `letsencrypt-prod` phai co truoc
    (Ingress dung TLS letsencrypt-prod).
  - Image GHCR phai ton tai (vd `ghcr.io/win95/awing-be:r2` — build/push
    truoc, xem docs/docker-k8s.md §4.1).

Chi dung python stdlib + pyyaml. Idempotent: chay lai cho ra file giong het.
Script tu verify bang cach parse lai output (multi-doc YAML hop le).
"""

import hashlib
import sys
from pathlib import Path

import yaml

# File Secret TEMPLATE — placeholder, khong bao gio render vao all.yaml.
SECRET_TEMPLATES = {"secret.yaml", "redis-secret.yaml", "keycloak-secret.yaml"}
# Job seed — apply rieng 1 lan, khong nam trong file gop.
EXCLUDED = SECRET_TEMPLATES | {"job-seed.yaml"}

HEADER = """# ======================================================================
# GENERATED — KHONG SUA TAY.
# Sinh bang: python3 k8s/render.py  (tu k8s/kustomization.yaml + cac manifest goc)
# Muon doi gi: sua manifest goc trong k8s/ roi chay lai script.
#
# Deploy 1 file:
#   kubectl apply -f k8s/all.yaml
# (phuong an thay the: kubectl apply -k k8s/)
#
# TRUOC KHI APPLY, bat buoc:
#   1. Tao 3 Secret that (KHONG co trong file nay — 3 file secret.yaml,
#      redis-secret.yaml, keycloak-secret.yaml chi la template placeholder):
#        kubectl create secret generic be-secret -n awing ...
#        kubectl create secret generic redis-secret -n awing ...
#        kubectl create secret generic keycloak-secret -n awing ...
#      (chi tiet: docs/docker-k8s.md §4.2)
#   2. Job seed apply RIENG 1 lan, khong nam trong file nay:
#        kubectl apply -f k8s/job-seed.yaml   (xem docs/docker-k8s.md §4.4)
#   3. cert-manager + ClusterIssuer `letsencrypt-prod` phai co truoc
#      (Ingress TLS dung letsencrypt-prod).
#   4. Image GHCR phai ton tai (vd ghcr.io/win95/awing-be:r2 — build/push
#      truoc, xem docs/docker-k8s.md §4.1).
# ======================================================================
"""


def main() -> int:
    k8s_dir = Path(__file__).resolve().parent
    kust_path = k8s_dir / "kustomization.yaml"
    out_path = k8s_dir / "all.yaml"

    kust = yaml.safe_load(kust_path.read_text(encoding="utf-8"))
    namespace = (kust or {}).get("namespace") or "awing"
    resources = (kust or {}).get("resources") or []
    if not resources:
        print("kustomization.yaml khong co resources", file=sys.stderr)
        return 1

    docs = []  # (source_file, doc)
    skipped = []
    for rel in resources:
        name = Path(rel).name
        if name in EXCLUDED:
            skipped.append(rel)
            continue
        path = k8s_dir / rel
        if not path.is_file():
            print(f"thieu file resource: {rel}", file=sys.stderr)
            return 1
        loaded = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]
        if not loaded:
            print(f"file rong/khong co document: {rel}", file=sys.stderr)
            return 1
        for doc in loaded:
            docs.append((rel, doc))

    # Namespace luon dung dau; giu nguyen thu tu goc cua cac document con lai.
    namespaces = [(s, d) for s, d in docs if d.get("kind") == "Namespace"]
    others = [(s, d) for s, d in docs if d.get("kind") != "Namespace"]
    ordered = namespaces + others

    injected = []  # (kind/name) da chen namespace
    for _src, doc in ordered:
        if doc.get("kind") == "Namespace":
            continue
        meta = doc.setdefault("metadata", {})
        if not meta.get("namespace"):
            meta["namespace"] = namespace
            injected.append(f"{doc.get('kind')}/{meta.get('name')}")

    rendered = []
    for _src, doc in ordered:
        rendered.append(
            yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=False)
        )
    text = HEADER + "\n---\n".join(r.strip("\n") for r in rendered) + "\n"
    out_path.write_text(text, encoding="utf-8")

    # Tu verify: parse lai output — phai la multi-doc YAML hop le,
    # so document dung bang so da render, moi resource namespaced deu co namespace.
    reparsed = [d for d in yaml.safe_load_all(text) if d]
    assert len(reparsed) == len(ordered), (
        f"parse lai: {len(reparsed)} docs != {len(ordered)} docs da render"
    )
    missing_ns = [
        f"{d.get('kind')}/{d.get('metadata', {}).get('name')}"
        for d in reparsed
        if d.get("kind") != "Namespace" and not d.get("metadata", {}).get("namespace")
    ]
    assert not missing_ns, f"thieu namespace sau render: {missing_ns}"
    assert "CHANGE_ME_" not in text, "all.yaml con chua CHANGE_ME_ (Secret template lot vao?)"
    assert "registry.example.com" not in text, "all.yaml con chua registry.example.com"

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    print(f"rendered {len(ordered)} document(s) -> {out_path} (sha256 {digest})")
    print(f"  bo qua (template/rieng): {', '.join(skipped) if skipped else 'khong co'}")
    print(f"  da chen namespace '{namespace}': {', '.join(injected) if injected else 'khong co — tat ca da co san'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
