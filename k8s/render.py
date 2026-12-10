#!/usr/bin/env python3
"""Render k8s/ thanh 2 bundle single-file: all-prod.yaml + all-staging.yaml
(1 file moi truong, deploy K8s chi ho tro 1 file).

Doc dung:
    python3 k8s/render.py                    # render CA 2 bien the
    python3 k8s/render.py --env prod         # chi production
    python3 k8s/render.py --env staging      # chi staging
    kubectl apply -f k8s/all-prod.yaml       # production
    kubectl apply -f k8s/all-staging.yaml    # staging

Doc doc:
  - Doc k8s/kustomization.yaml, lay dung thu tu `resources`.
  - BO QUA 3 file Secret TEMPLATE (secret.yaml, redis-secret.yaml,
    keycloak-secret.yaml): chi la placeholder CHANGE_ME_* — Secret that
    (`be-secret`, `redis-secret`, `keycloak-secret`) phai tao rieng bang
    `kubectl create secret` TRUOC khi apply (xem docs/docker-k8s.md §4.2).
  - Namespace luon dung dau output (no da dung dau trong kustomization —
    giu thu tu goc, chi dam bao Namespace dau tien).
  - Moi document co kind khac `Namespace`, neu thieu `metadata.namespace`
    thi chen namespace tu kustomization (pmo), neu da co thi giu nguyen.

Moi truong (quyet dinh 2026-12-04, xem ke-hoach-deploy-2-moi-truong.md):
  - CA 2 env dung CHUNG namespace `pmo`, KHAC CLUSTER — khong co
    namespace rieng cho staging.
  - Chi khac nhau: host/domain + gia tri config chua hostname (xem
    HOST_OVERRIDES). Ten TLS secret giu nguyen ca 2 env (khac cluster
    nen khong dung ten); ingressClassName `haproxy` ca 2 env.
  - Prod: api.awing.cloud + auth.awing.cloud (be-tls / keycloak-tls).
  - Staging: api.awifi.vn + auth.awifi.vn — apex awifi.vn KHONG dung
    truc tiep, moi thu qua subdomain.
  - CI deploy nhanh `master` cho CA 2 env (TAM THOI — sau nay doi nhanh
    staging rieng; xem plan 2 moi truong).
  - NGOAI LE duy nhat: ConfigMap `keycloak-realm` embed ca 2 bo
    redirectUris/webOrigins (prod + staging) trong CA 2 bundle — realm
    la 1 file dung chung, Keycloak moi env chi phuc vu host cua no
    (KC_HOSTNAME theo env). Verify staging cho phep `awing.cloud`
    xuat hien RIENG trong ConfigMap nay.

KHONG sua tay k8s/all-*.yaml — sua manifest goc roi chay lai script nay.

Yeu cau truoc khi apply bundle:
  - cert-manager + ClusterIssuer `letsencrypt-prod` phai co truoc
    (Ingress dung TLS letsencrypt-prod).
  - Image registry.awing.vn phai ton tai
    (vd `registry.awing.vn/awing-dev/pmo-web-api:$BUILD_NUMBER` — build/push
    truoc, xem docs/docker-k8s.md §4.1).

Chi dung python stdlib + pyyaml. Idempotent: chay lai cho ra file giong het.
Script tu verify bang cach parse lai output (multi-doc YAML hop le).
"""

import argparse
import hashlib
import sys
from pathlib import Path

import yaml

# File Secret TEMPLATE — placeholder, khong bao gio render vao bundle.
SECRET_TEMPLATES = {"secret.yaml", "redis-secret.yaml", "keycloak-secret.yaml"}
EXCLUDED = SECRET_TEMPLATES

# Host prod -> staging. Thu tu thay the: dai truoc (tranh `cms.awing.cloud`
# bi thay thanh `cms.home.awifi.vn` khi thay `awing.cloud` truoc).
# Chi thay chuoi `*.awing.cloud` — registry.awing.vn / awing.vn (brand,
# email) KHONG doi. Chi co trong bundle staging; prod giu nguyen manifest.
HOST_OVERRIDES = (
    ("no-reply@awing.cloud", "no-reply@awifi.vn"),
    ("auth.awing.cloud", "auth.awifi.vn"),
    ("cms.awing.cloud", "cms.awifi.vn"),
    ("api.awing.cloud", "api.awifi.vn"),
    ("awing.cloud", "home.awifi.vn"),
)

# So PVC/volumeClaimTemplate (de verify storageClassName).
EXPECTED_PVC_COUNT = 4  # be-data + be-db-data + keycloak-db-data + redis-data


def header_for(env: str, bundle: str) -> str:
    """Header bundle theo env (DNS + ten file apply thay theo env)."""
    label = "PRODUCTION (awing.cloud)" if env == "prod" else "STAGING (home.awifi.vn)"
    dns = "api.awing.cloud + auth.awing.cloud"
    if env == "staging":
        dns = "api.awifi.vn + auth.awifi.vn"
    return f"""# ======================================================================
# GENERATED — KHONG SUA TAY.
# Sinh bang: python3 k8s/render.py [--env prod|staging|all]  (tu k8s/kustomization.yaml + cac manifest goc)
# Muon doi gi: sua manifest goc trong k8s/ roi chay lai script.
#
# BIEN THE: {label} — namespace `pmo` (chung ca 2 env, khac cluster).
#
# Deploy 1 file:
#   kubectl apply -f k8s/{bundle}
# (phuong an thay the: kubectl apply -k k8s/)
#
# TRUOC KHI APPLY, bat buoc:
#   1. Tao 3 Secret that (KHONG co trong file nay — 3 file secret.yaml,
#      redis-secret.yaml, keycloak-secret.yaml chi la template placeholder):
#        kubectl create secret generic be-secret -n pmo ...
#        kubectl create secret generic redis-secret -n pmo ...
#        kubectl create secret generic keycloak-secret -n pmo ...
#      (chi tiet: docs/docker-k8s.md §4.2)
#   2. cert-manager + ClusterIssuer `letsencrypt-prod` phai co truoc
#      (Ingress TLS dung letsencrypt-prod).
#   3. Image registry.awing.vn phai ton tai
#      (vd registry.awing.vn/awing-dev/pmo-web-api:$BUILD_NUMBER — build/push
#      truoc, CI thay $BUILD_NUMBER bang so that sau khi render;
#      xem docs/docker-k8s.md §4.1).
#   4. Secret `registry-dev-secret` (docker-registry, server
#      registry.awing.vn) tao tay trong namespace pmo truoc khi apply —
#      pod BE keo image qua imagePullSecrets nay.
#   5. DNS: {dns} tro ve IP public cua Ingress controller.
# ======================================================================
"""


def replace_hosts(value, overrides) -> object:
    """Thay chuoi host prod -> staging (de quy dict/list/str)."""
    if isinstance(value, str):
        for old, new in overrides:
            if old in value:
                value = value.replace(old, new)
        return value
    if isinstance(value, dict):
        return {k: replace_hosts(v, overrides) for k, v in value.items()}
    if isinstance(value, list):
        return [replace_hosts(v, overrides) for v in value]
    return value


def render_bundle(k8s_dir: Path, out_path: Path, namespace: str,
                  resources: list[str], env: str) -> None:
    """Render 1 bien the (prod|staging) ra out_path."""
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
            raise SystemExit(1)
        loaded = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]
        if not loaded:
            print(f"file rong/khong co document: {rel}", file=sys.stderr)
            raise SystemExit(1)
        for doc in loaded:
            docs.append((rel, doc))

    if env == "staging":
        # NGOAI LE: ConfigMap keycloak-realm KHONG thay host — realm dung
        # chung ca 2 env, giu ca 2 bo redirectUris/webOrigins (prod +
        # staging) trong moi bundle; Keycloak moi env chi phuc vu host
        # cua no (KC_HOSTNAME theo env).
        docs = [
            (src, doc)
            if (doc.get("kind") == "ConfigMap"
                and doc.get("metadata", {}).get("name") == "keycloak-realm")
            else (src, replace_hosts(doc, HOST_OVERRIDES))
            for src, doc in docs
        ]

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
    text = header_for(env, out_path.name) + "\n---\n".join(r.strip("\n") for r in rendered) + "\n"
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
    wrong_ns = [
        f"{d.get('kind')}/{d.get('metadata', {}).get('name')}"
        f"={d.get('metadata', {}).get('namespace')}"
        for d in reparsed
        if d.get("kind") != "Namespace" and d.get("metadata", {}).get("namespace") != "pmo"
    ]
    assert not wrong_ns, f"namespace sai (ky vong pmo): {wrong_ns}"
    assert "namespace: awing" not in text, "bundle con `namespace: awing`"
    assert "CHANGE_ME_" not in text, "bundle con chua CHANGE_ME_ (Secret template lot vao?)"
    assert "registry.example.com" not in text, "bundle con chua registry.example.com"
    sc_count = text.count("storageClassName: csi-cephfs-sc")
    assert sc_count == EXPECTED_PVC_COUNT, (
        f"storageClassName csi-cephfs-sc xuat hien {sc_count} lan, "
        f"ky vong {EXPECTED_PVC_COUNT} (moi PVC/VCT)"
    )
    if env == "prod":
        for doc in reparsed:
            is_realm = (
                doc.get("kind") == "ConfigMap"
                and doc.get("metadata", {}).get("name") == "keycloak-realm"
            )
            dump = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
            if is_realm:
                # Realm dung chung ca 2 env: chua ca 2 bo URI ngay trong bundle prod.
                assert "https://awing.cloud" in dump, "realm prod thieu URI prod"
                assert "https://home.awifi.vn" in dump, "realm prod thieu URI staging"
            else:
                assert "awifi.vn" not in dump, (
                    f"bundle prod lan host awifi.vn trong "
                    f"{doc.get('kind')}/{doc.get('metadata', {}).get('name')}"
                )
    else:  # staging — ngoai le: ConfigMap keycloak-realm chua ca 2 bo URI
        for doc in reparsed:
            is_realm = (
                doc.get("kind") == "ConfigMap"
                and doc.get("metadata", {}).get("name") == "keycloak-realm"
            )
            dump = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
            if is_realm:
                assert "https://awing.cloud" in dump, "realm staging thieu URI prod"
                assert "https://home.awifi.vn" in dump, "realm staging thieu URI staging"
            else:
                assert "awing.cloud" not in dump, (
                    f"bundle staging lan host awing.cloud trong "
                    f"{doc.get('kind')}/{doc.get('metadata', {}).get('name')}"
                )

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    print(f"rendered {len(ordered)} document(s) -> {out_path} (sha256 {digest})")
    print(f"  bo qua (template/rieng): {', '.join(skipped) if skipped else 'khong co'}")
    print(f"  da chen namespace '{namespace}': {', '.join(injected) if injected else 'khong co — tat ca da co san'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Render k8s bundles theo env.")
    parser.add_argument("--env", choices=["prod", "staging", "all"], default="all",
                        help="bien the can render (mac dinh: ca 2)")
    args = parser.parse_args()
    envs = ["prod", "staging"] if args.env == "all" else [args.env]

    k8s_dir = Path(__file__).resolve().parent
    kust_path = k8s_dir / "kustomization.yaml"
    legacy = k8s_dir / "all.yaml"

    kust = yaml.safe_load(kust_path.read_text(encoding="utf-8"))
    namespace = (kust or {}).get("namespace") or "pmo"
    resources = (kust or {}).get("resources") or []
    if not resources:
        print("kustomization.yaml khong co resources", file=sys.stderr)
        return 1

    for env in envs:
        print(f"== env: {env} ==")
        render_bundle(k8s_dir, k8s_dir / f"all-{env}.yaml", namespace, resources, env)
    if legacy.is_file():
        print(f"LUU Y: {legacy} (ban prod cu) da thay bang "
              f"all-prod.yaml / all-staging.yaml — xoa file cu.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
