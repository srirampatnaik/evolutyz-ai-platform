#!/usr/bin/env python3
"""HOSTED-MODE REHEARSAL + RESOURCE TEST. Everything runs in throw-away Docker containers on this machine; nothing external is
contacted, no paid provider is called (mock providers), and the developer's real database / Brain is never touched.

    backend/.venv/bin/python scripts/hosted/rehearsal.py --image evolutyz-hosted:test [--cpus 0.1 --memory 512m] [--report out.json]

Stack (private Docker network): PostgreSQL+pgvector  <- PgBouncer 1.2x (transaction pooling, TLS, like Neon's pooled endpoint)
                               MinIO (S3, path-style, like Neon Object Storage)   mock AI providers (real SDK clients talk to it)
                               the hosted image under test, limited to --memory / --cpus (Render Free: 512 MB, 0.1 CPU).
It provisions the database with db/neon/provision_roles.sql as a NON-superuser owner, migrates over the direct connection, creates
the first administrator with app.auth.bootstrap, loads the evaluation set, then drives the real HTTP API like browsers would and
samples container memory / CPU throughout.
"""
import argparse
import base64
import json
import os
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import boto3
import httpx
import psycopg2
from botocore.config import Config

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
VENV = BACKEND / ".venv" / "bin"
ORIGIN = "https://rehearsal.example.test"


def sh(*args, check=True, env=None, cwd=None, timeout=300):
    r = subprocess.run(args, capture_output=True, text=True, env=env, cwd=cwd, timeout=timeout)
    if check and r.returncode != 0:
        raise SystemExit(f"command failed: {' '.join(args[:4])}...\n{r.stdout[-800:]}\n{r.stderr[-800:]}")
    return r


def free_port():
    import socket
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def wait(pred, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if pred():
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit(f"timed out waiting for {what}")


class Sampler(threading.Thread):
    """Samples `docker stats` (memory excl. page cache as Docker reports it, CPU%) about once a second."""

    def __init__(self, container):
        super().__init__(daemon=True)
        self.c, self.stop_flag, self.rows, self.phase = container, False, [], "start"

    def run(self):
        while not self.stop_flag:
            r = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.CPUPerc}}", self.c], capture_output=True, text=True)
            m = re.match(r"([\d.]+)(MiB|GiB|KiB)", r.stdout.strip())
            if m:
                mem = float(m.group(1)) * {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024}[m.group(2)]
                cpu = float(r.stdout.split("|")[1].strip().rstrip("%") or 0)
                self.rows.append((time.time(), self.phase, mem, cpu))
            time.sleep(0.3)

    def peak(self, phase=None):
        v = [r[2] for r in self.rows if phase is None or r[1] == phase]
        return round(max(v), 1) if v else None

    def mean(self, phase):
        v = [r[2] for r in self.rows if r[1] == phase]
        return round(statistics.mean(v), 1) if v else None


def proc_rss(container):
    code = ("import os\nfor p in sorted(os.listdir('/proc')):\n if p.isdigit():\n  try:\n   s=open(f'/proc/{p}/status').read()\n"
            "   n=[l for l in s.splitlines() if l.startswith('Name:')][0].split()[1]; r=[l for l in s.splitlines() if l.startswith('VmRSS:')][0].split()[1]\n"
            "   print(n, int(r)//1024)\n  except Exception: pass\n")
    r = subprocess.run(["docker", "exec", container, "python", "-c", code], capture_output=True, text=True)
    out = {}
    for line in r.stdout.splitlines():
        n, mb = line.split()
        out[n] = out.get(n, 0) + int(mb)
    return out


class Api:
    def __init__(self, base):
        self.base, self.cookie, self.csrf = base, None, None
        self.http = httpx.Client(timeout=900)

    def req(self, method, path, **kw):
        h = {"Origin": ORIGIN, **kw.pop("headers", {})}
        if self.cookie:
            h["Cookie"] = self.cookie
        if method != "GET" and self.csrf:
            h["X-CSRF-Token"] = self.csrf
        t = time.perf_counter()
        r = self.http.request(method, f"{self.base}{path}", headers=h, **kw)
        r.elapsed_s = time.perf_counter() - t
        return r

    def login(self, email, password):
        r = self.req("POST", "/api/v1/auth/login", json={"email": email, "password": password})
        assert r.status_code == 200, r.text
        self.cookie = r.headers["set-cookie"].split(";")[0]
        self.csrf = r.json()["csrf_token"]
        return r


def main():
    global ORIGIN
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="evolutyz-hosted:test")
    ap.add_argument("--cpus", default="0.1")
    ap.add_argument("--memory", default="512m")
    ap.add_argument("--report", default=str(Path(tempfile.gettempdir()) / "rehearsal-report.json"))
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--moto-server", default=None)
    ap.add_argument("--preview", action="store_true", help="stop after the accounts step, keep everything running, and print the address and logins (for looking at the UI)")
    args = ap.parse_args()

    preview_port = free_port() if args.preview else 0
    if args.preview:
        ORIGIN = f"http://127.0.0.1:{preview_port}"      # a browser on this computer will send exactly this Origin
    tag = uuid.uuid4().hex[:6]
    net = f"evz-reh-{tag}"
    names = {k: f"evz-reh-{k}-{tag}" for k in ("pg", "pb", "mock", "app")}
    moto_proc = None
    admin_pw, app_pw, mig_pw, owner_pw = (secrets.token_hex(16), secrets.token_hex(32), secrets.token_hex(32), secrets.token_hex(24))
    s3_key, s3_secret = secrets.token_hex(8), secrets.token_hex(16)
    session_secret = secrets.token_urlsafe(48)
    pg_port, pb_port, minio_port = free_port(), free_port(), free_port()
    work = Path(tempfile.mkdtemp(prefix="evz-reh-"))
    report = {"limits": {"cpus": args.cpus, "memory": args.memory}, "image": args.image}
    sampler = None
    try:
        print("== building throw-away infrastructure")
        # TLS for the pooler (the hosted image verifies the server certificate, so test it for real)
        certs = work / "certs"; certs.mkdir()
        sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(certs / "ca.key"), "-out", str(certs / "ca.pem"), "-days", "2", "-subj", "/CN=evz-test-ca")
        sh("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(certs / "server.key"), "-out", str(certs / "server.csr"), "-subj", "/CN=pgbouncer")
        (certs / "ext.cnf").write_text("subjectAltName=DNS:pgbouncer\n")
        sh("openssl", "x509", "-req", "-in", str(certs / "server.csr"), "-CA", str(certs / "ca.pem"), "-CAkey", str(certs / "ca.key"), "-CAcreateserial",
           "-out", str(certs / "server.crt"), "-days", "2", "-extfile", str(certs / "ext.cnf"))
        for f in certs.iterdir():
            f.chmod(0o644)
        (work / "pgbouncer.ini").write_text(
            f"[databases]\n* = host={names['pg']} port=5432\n[pgbouncer]\nlisten_addr = 0.0.0.0\nlisten_port = 6432\nauth_type = plain\n"
            "auth_file = /etc/pgbouncer/userlist.txt\npool_mode = transaction\nmax_client_conn = 300\ndefault_pool_size = 5\nmax_prepared_statements = 1000\n"
            "ignore_startup_parameters = extra_float_digits,options\nadmin_users = postgres\nstats_users = postgres\n"
            "client_tls_sslmode = require\nclient_tls_key_file = /certs/server.key\nclient_tls_cert_file = /certs/server.crt\n")
        (work / "userlist.txt").write_text(f'"postgres" "{admin_pw}"\n"evolutyz_app" "{app_pw}"\n')

        sh("docker", "network", "create", net)
        sh("docker", "run", "-d", "--rm", "--name", names["pg"], "--network", net, "-p", f"127.0.0.1:{pg_port}:5432", "-e", f"POSTGRES_PASSWORD={admin_pw}", "pgvector/pgvector:pg16")
        wait(lambda: psycopg2.connect(host="127.0.0.1", port=pg_port, user="postgres", password=admin_pw, dbname="postgres", connect_timeout=2).close() or True, 90, "postgres")
        c = psycopg2.connect(host="127.0.0.1", port=pg_port, user="postgres", password=admin_pw, dbname="postgres"); c.autocommit = True
        cur = c.cursor()
        cur.execute(f"CREATE ROLE neon_owner_sim LOGIN CREATEROLE CREATEDB PASSWORD '{owner_pw}'")      # like Neon's owner: NOT a superuser
        cur.execute("CREATE DATABASE appdb OWNER neon_owner_sim"); c.close()
        c = psycopg2.connect(host="127.0.0.1", port=pg_port, user="postgres", password=admin_pw, dbname="appdb"); c.autocommit = True
        c.cursor().execute("CREATE EXTENSION IF NOT EXISTS vector"); c.close()
        c = psycopg2.connect(host="127.0.0.1", port=pg_port, user="neon_owner_sim", password=owner_pw, dbname="appdb"); c.autocommit = True
        cur = c.cursor()
        cur.execute((ROOT / "db" / "neon" / "provision_roles.sql").read_text())
        cur.execute("ALTER ROLE evolutyz_migrator PASSWORD %s", (mig_pw,)); cur.execute("ALTER ROLE evolutyz_app PASSWORD %s", (app_pw,)); c.close()
        env = {**os.environ, "ENVIRONMENT": "development", "DEPLOYMENT_MODE": "local", "DATABASE_URL": f"postgresql://evolutyz_app:{app_pw}@127.0.0.1:{pg_port}/appdb",
               "MIGRATION_DATABASE_URL": f"postgresql://evolutyz_migrator:{mig_pw}@127.0.0.1:{pg_port}/appdb", "MIGRATION_ROLE": "evolutyz_owner"}
        env.pop("DEV_AUTH_ENABLED", None)
        sh(str(VENV / "alembic"), "upgrade", "head", env=env, cwd=BACKEND)
        r = sh(str(VENV / "python"), "-m", "app.database.privileges", env=env, cwd=BACKEND, check=False)
        report["privilege_check"] = (r.stdout + r.stderr).strip()[-300:]
        print("   privilege check:", report["privilege_check"][-120:])

        sh("docker", "run", "-d", "--rm", "--name", names["pb"], "--network", net, "--network-alias", "pgbouncer", "-p", f"127.0.0.1:{pb_port}:6432",
           "-v", f"{work}/pgbouncer.ini:/etc/pgbouncer/pgbouncer.ini:ro", "-v", f"{work}/userlist.txt:/etc/pgbouncer/userlist.txt:ro", "-v", f"{certs}:/certs:ro", "edoburu/pgbouncer:latest")
        wait(lambda: psycopg2.connect(host="127.0.0.1", port=pb_port, user="evolutyz_app", password=app_pw, dbname="appdb", sslmode="require", connect_timeout=2).close() or True, 60, "pgbouncer")
        # S3-compatible object store (path-style, SigV4) standing in for Neon Object Storage: `moto_server` on THIS computer (the hosted
        # container reaches it through host.docker.internal). Install once: pip install "moto[s3,server]"
        moto = args.moto_server or shutil.which("moto_server")
        if not moto:
            raise SystemExit("moto_server not found: pip install 'moto[s3,server]' (or pass --moto-server /path/to/moto_server)")
        moto_proc = subprocess.Popen([moto, "-H", "0.0.0.0", "-p", str(minio_port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        s3 = boto3.client("s3", endpoint_url=f"http://127.0.0.1:{minio_port}", aws_access_key_id=s3_key, aws_secret_access_key=s3_secret, region_name="us-east-1",
                          config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"))
        wait(lambda: s3.list_buckets() is not None, 60, "the S3 stand-in"); s3.create_bucket(Bucket="evz")
        sh("docker", "run", "-d", "--rm", "--name", names["mock"], "--network", net, "-v", f"{ROOT}/scripts/hosted:/mock:ro", "-e", "MOCK_HOST=0.0.0.0",
           "-e", "MOCK_DELAY_SECONDS=1.0", "python:3.12-slim", "python", "/mock/mock_providers.py", "9099")

        print("== first administrator + evaluation set (from the 'trusted machine', through the pooler + S3)")
        tools_env = {**env, "DATABASE_URL": f"postgresql://evolutyz_app:{app_pw}@127.0.0.1:{pb_port}/appdb?sslmode=require", "PUBLIC_BASE_URL": ORIGIN,
                     "KNOWLEDGE_STORAGE_BACKEND": "s3", "S3_ENDPOINT_URL": f"http://127.0.0.1:{minio_port}", "S3_BUCKET": "evz", "S3_ACCESS_KEY": s3_key,
                     "S3_SECRET_KEY": s3_secret, "EVALUATION_SCOPE": "product:eval-early-access", "DB_PREPARED_STATEMENTS": "off", "REDIS_URL": ""}
        r = sh(str(VENV / "python"), "-m", "app.auth.bootstrap", "--email", "admin@rehearsal.test", "--name", "Rehearsal Admin", "--invite", env=tools_env, cwd=BACKEND)
        admin_token = re.search(r"#t=(\S+)", r.stdout).group(1)
        r = sh(str(VENV / "python"), str(ROOT / "scripts/hosted/init_evaluation_set.py"), env=tools_env, cwd=BACKEND, timeout=600)
        print("   " + "\n   ".join(r.stdout.strip().splitlines()[-6:]))
        report["init_evaluation_set"] = r.stdout.strip().splitlines()[-8:]

        print(f"== starting the hosted image with --cpus {args.cpus} --memory {args.memory}")
        pw_env = {
            "DATABASE_URL": f"postgresql://evolutyz_app:{app_pw}@pgbouncer:6432/appdb?sslmode=require", "SSL_CERT_FILE": "/certs/ca.pem",
            "SESSION_SECRET": session_secret, "PUBLIC_BASE_URL": ORIGIN, "QUOTAS_ENABLED": "true", "EVALUATION_ONLY": "true", "EARLY_ACCESS_MODE": "true",
            "KNOWLEDGE_STORAGE_BACKEND": "s3", "S3_ENDPOINT_URL": f"http://host.docker.internal:{minio_port}", "S3_BUCKET": "evz", "S3_ACCESS_KEY": s3_key, "S3_SECRET_KEY": s3_secret,
            "LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "mock-key", "ANTHROPIC_BASE_URL": f"http://{names['mock']}:9099",
            "IMAGE_PROVIDER": "openai", "OPENAI_API_KEY": "mock-key", "OPENAI_BASE_URL": f"http://{names['mock']}:9099/v1", "REDIS_URL": "",
            "QUOTA_USER_JOBS_PER_DAY": "200", "QUOTA_USER_REWRITES_PER_DAY": "200", "QUOTA_USER_IMAGE_RETRIES_PER_DAY": "200",
            "QUOTA_GLOBAL_JOBS_PER_MONTH": "1000", "QUOTA_GLOBAL_REWRITES_PER_MONTH": "1000", "QUOTA_GLOBAL_IMAGE_CALLS_PER_MONTH": "5000",
            "QUOTA_MAX_ACTIVE_JOBS_PER_USER": "1", "QUOTA_MAX_ACTIVE_JOBS_GLOBAL": "3", "BLOG_JOB_CONCURRENCY": "1", "PORT": "10000",
        }
        if args.preview:
            # Looking at the UI over plain http on this computer: the strict hosted validator (https, Secure cookies) is switched to
            # its local counterpart, everything else (evaluation-only, quotas, S3, pooler + TLS to the database) stays as hosted.
            pw_env.update({"DEPLOYMENT_MODE": "local", "ENVIRONMENT": "production", "SESSION_COOKIE_SECURE": "false", "DEV_AUTH_ENABLED": "false"})
        pw_env.update(json.loads(os.environ.get("REHEARSAL_EXTRA_ENV", "{}")))
        run_args = ["docker", "run", "-d", "--name", names["app"], "--network", net, "-p", f"127.0.0.1:{preview_port}:10000", "--memory", args.memory, "--memory-swap", args.memory,
                    "--cpus", args.cpus, "-v", f"{certs}:/certs:ro"]
        for k, v in pw_env.items():
            run_args += ["-e", f"{k}={v}"]
        t0 = time.time()
        sh(*run_args, args.image)
        host_port = sh("docker", "port", names["app"], "10000/tcp").stdout.strip().split(":")[-1]
        base = f"http://127.0.0.1:{host_port}"
        sampler = Sampler(names["app"]); sampler.start()
        probe = httpx.Client(timeout=5)
        wait(lambda: probe.get(f"{base}/health").status_code == 200, 600, "the hosted service to answer /health")
        report["startup_seconds_to_health"] = round(time.time() - t0, 1)
        wait(lambda: probe.get(f"{base}/api/v1/auth/me").status_code == 401, 120, "the API through the proxy")
        report["startup_seconds_to_api"] = round(time.time() - t0, 1)
        print(f"   health after {report['startup_seconds_to_health']}s, API after {report['startup_seconds_to_api']}s")
        sampler.phase = "idle"; time.sleep(25)
        report["idle_memory_mib"] = sampler.mean("idle"); report["idle_processes_mib"] = proc_rss(names["app"])
        print("   idle memory MiB:", report["idle_memory_mib"], report["idle_processes_mib"])
        h = probe.get(f"{base}/health"); report["health_body"] = h.json(); report["docs_public"] = probe.get(f"{base}/api/v1/docs").status_code
        report["openapi_public"] = probe.get(f"{base}/api/v1/openapi.json").status_code

        print("== accounts")
        sampler.phase = "accounts"
        anon = Api(base)
        t = time.perf_counter()
        r = anon.req("POST", "/api/v1/auth/invites/accept", json={"token": admin_token, "password": "rehearsal admin passphrase 1", "display_name": "Rehearsal Admin"})
        assert r.status_code == 201, r.text
        report["accept_invite_seconds"] = round(r.elapsed_s, 2)
        admin = Api(base); lr = admin.login("admin@rehearsal.test", "rehearsal admin passphrase 1"); report["login_seconds"] = round(lr.elapsed_s, 2)
        roles = {"mia": ["content_editor"], "rob": ["content_reviewer"], "ana": ["content_editor"], "ben": ["content_editor"]}
        users = {}
        for n, rl in roles.items():
            inv = admin.req("POST", "/api/v1/admin/invites", json={"email": f"{n}@rehearsal.test", "display_name": n.capitalize(), "roles": rl}); assert inv.status_code == 201, inv.text
            tok = re.search(r"#t=(\S+)", inv.json()["link"]).group(1)
            u = Api(base); acc = u.req("POST", "/api/v1/auth/access/redeem", json={"token": tok}); assert acc.status_code == 200, acc.text      # private link, no password
            u.cookie = acc.headers["set-cookie"].split(";")[0]; u.csrf = acc.json()["csrf_token"]; users[n] = u
        cand = admin.req("GET", "/api/v1/evaluation/candidates").json()
        for d in cand["documents"]:
            assert admin.req("POST", "/api/v1/evaluation/authorizations", json={"subject_type": "DOCUMENT", "subject_id": d["id"], "note": "rehearsal: public sample"}).status_code == 201
        for c_ in cand["constitutions"][:1]:
            assert admin.req("POST", "/api/v1/evaluation/authorizations", json={"subject_type": "CONSTITUTION", "subject_id": c_["id"], "note": "rehearsal: proposed"}).status_code == 201
        rd = users["mia"].req("GET", "/api/v1/blog/readiness").json()
        report["readiness"] = {"can_generate": rd["can_generate"], "evaluation": rd.get("evaluation"), "blockers": rd["blockers"], "docs": rd["evidence"]["approved_documents"]}
        print("   readiness:", report["readiness"])
        assert rd["can_generate"], rd

        if args.preview:
            args.keep = True
            sample = {"topic": "How Evolutyz approaches quality engineering", "audience": "Engineering leaders", "brief": "Explain the company approach using the evidence provided.", "visual_mode": "FULL"}
            r = users["mia"].req("POST", "/api/v1/blog/jobs", json=sample, headers={"Idempotency-Key": uuid.uuid4().hex}); assert r.status_code == 202, r.text
            while users["mia"].req("GET", f"/api/v1/blog/jobs/{r.json()['id']}").json()["status"] in ("QUEUED", "RUNNING"):
                time.sleep(1)
            inv = admin.req("POST", "/api/v1/admin/invites", json={"email": "newreviewer@rehearsal.test", "display_name": "Nora", "roles": ["content_editor"]}); link1 = inv.json()["link"]
            rob_uid = next(u["id"] for u in admin.req("GET", "/api/v1/admin/users").json() if u["email"] == "rob@rehearsal.test")
            link2 = admin.req("POST", f"/api/v1/admin/users/{rob_uid}/access-link").json()["link"]
            link3 = admin.req("POST", "/api/v1/admin/invites", json={"email": "qa@rehearsal.test", "display_name": "QA", "roles": ["content_editor"]}).json()["link"]
            print("\nQA-LINK:", link3)
            print("\nPRIVATE LINKS (single use, not yet opened):")
            print("   first-time editor 'Nora':", link1)
            print("   returning reviewer 'Rob':", link2)
            print(f"\nPREVIEW READY: {base}   (Origin checks expect {ORIGIN}; open the address above in a browser on this computer)")
            print("   Administrator password sign-in (private): admin@rehearsal.test / rehearsal admin passphrase 1")
            print("   Marketing users have NO password: use the private links printed above. ana@, ben@, mia@ and rob@ exist already (an admin can create new links for them).")
            print(f"   stop it with: docker rm -f {' '.join(names.values())}; docker network rm {net}")
            return

        print("== one full generation (article + 3 images)")
        sampler.phase = "generation"
        mia = users["mia"]
        body = {"topic": "How Evolutyz approaches quality engineering", "audience": "Engineering leaders", "brief": "Explain the company approach using the evidence provided.", "visual_mode": "FULL"}
        t = time.perf_counter()
        r = mia.req("POST", "/api/v1/blog/jobs", json=body, headers={"Idempotency-Key": uuid.uuid4().hex}); assert r.status_code == 202, r.text
        jid = r.json()["id"]
        while True:
            j = mia.req("GET", f"/api/v1/blog/jobs/{jid}").json()
            if j["status"] not in ("QUEUED", "RUNNING"):
                break
            time.sleep(1.0)
        report["generation_seconds"] = round(time.perf_counter() - t, 1); report["generation_status"] = j["status"]; report["generation_images"] = [i["state"] for i in j["images"]]
        report["generation_peak_memory_mib"] = sampler.peak("generation")
        print(f"   {j['status']} in {report['generation_seconds']}s; images {report['generation_images']}; peak {report['generation_peak_memory_mib']} MiB")
        did = j["draft_id"]; assert did, j

        print("== long-running manual image request through the Next.js proxy (provider takes 45 s; the proxy default would cut it at 30 s)")
        sampler.phase = "slow_image"
        mock_port = sh("docker", "port", names["mock"], "9099/tcp", check=False).stdout.strip()
        slot = next(i for i in range(3))
        # make slot 0 retryable: remove its picture (keeps the concept), then regenerate it while the provider is slow
        rm = mia.req("DELETE", f"/api/v1/blog/drafts/{did}/images/{slot}?mode=asset"); assert rm.status_code == 200, rm.text
        sh("docker", "exec", names["mock"], "python", "-c",
           "import urllib.request,json;urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:9099/control',data=json.dumps({'images':45}).encode(),method='POST'))")
        t = time.perf_counter()
        r = mia.req("POST", f"/api/v1/blog/drafts/{did}/images/{slot}/generate", json={})
        report["slow_image_request"] = {"status": r.status_code, "seconds": round(time.perf_counter() - t, 1),
                                        "state": (r.json()["image_suggestions"][slot]["state"] if r.status_code == 200 else r.text[:120])}
        sh("docker", "exec", names["mock"], "python", "-c",
           "import urllib.request,json;urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:9099/control',data=json.dumps({'images':1}).encode(),method='POST'))")
        report["slow_image_peak_memory_mib"] = sampler.peak("slow_image")
        print("   ", report["slow_image_request"], "peak", report["slow_image_peak_memory_mib"], "MiB")

        print("== image retrieval + export")
        sampler.phase = "images_export"
        lat = {"image": [], "zip": [], "html": [], "md": []}
        for _ in range(8):
            for i in range(3):
                r = mia.req("GET", f"/api/v1/blog/drafts/{did}/images/{i}"); assert r.status_code == 200 and r.content[:4] == b"\x89PNG"; lat["image"].append(r.elapsed_s)
            r = mia.req("GET", f"/api/v1/blog/drafts/{did}/export?format=zip"); assert r.status_code == 200; lat["zip"].append(r.elapsed_s); zip_bytes = len(r.content)
            r = mia.req("GET", f"/api/v1/blog/drafts/{did}/export?format=html"); assert r.status_code == 200 and "EVALUATION DRAFT" in r.text; lat["html"].append(r.elapsed_s)
            r = mia.req("GET", f"/api/v1/blog/drafts/{did}/export?format=markdown"); assert r.status_code == 200; lat["md"].append(r.elapsed_s)
        report["export_zip_bytes"] = zip_bytes
        report["latency_seconds"] = {k: {"mean": round(statistics.mean(v), 2), "max": round(max(v), 2)} for k, v in lat.items()}
        report["images_export_peak_memory_mib"] = sampler.peak("images_export")
        print("   latency:", report["latency_seconds"], "peak", report["images_export_peak_memory_mib"], "MiB")

        print("== concurrent users (4 browsers: pages + API + exports at once)")
        sampler.phase = "concurrency"
        errs, times = [], []
        def browse(u, name):
            try:
                for _ in range(6):
                    for path in ("/", "/blog", "/library", f"/blog/{did}"):
                        t_ = time.perf_counter(); r_ = httpx.get(f"{base}{path}", timeout=300); times.append(time.perf_counter() - t_)
                        if r_.status_code != 200: errs.append((path, r_.status_code))
                    for path in ("/api/v1/blog/drafts", f"/api/v1/blog/drafts/{did}", "/api/v1/blog/readiness", "/api/v1/blog/usage", "/api/v1/auth/me"):
                        r_ = u.req("GET", path); times.append(r_.elapsed_s)
                        if r_.status_code != 200: errs.append((path, r_.status_code))
                    r_ = u.req("GET", f"/api/v1/blog/drafts/{did}/export?format=zip"); times.append(r_.elapsed_s)
                    if r_.status_code != 200: errs.append(("zip", r_.status_code))
            except Exception as exc:
                errs.append((name, repr(exc)[:100]))
        ths = [threading.Thread(target=browse, args=(users[n], n)) for n in ("mia", "rob", "ana", "ben")]
        t = time.perf_counter(); [x.start() for x in ths]; [x.join() for x in ths]
        report["concurrency"] = {"requests": len(times), "errors": errs[:5], "n_errors": len(errs), "p50_s": round(statistics.median(times), 2),
                                 "p95_s": round(sorted(times)[int(len(times) * 0.95) - 1], 2), "max_s": round(max(times), 2), "wall_s": round(time.perf_counter() - t, 1)}
        report["concurrency_peak_memory_mib"] = sampler.peak("concurrency")
        print("   ", report["concurrency"], "peak", report["concurrency_peak_memory_mib"], "MiB")

        print("== database connections (through PgBouncer and on PostgreSQL)")
        c = psycopg2.connect(host="127.0.0.1", port=pg_port, user="postgres", password=admin_pw, dbname="appdb"); c.autocommit = True
        cur = c.cursor(); cur.execute("SELECT count(*) FROM pg_stat_activity WHERE usename = 'evolutyz_app'"); report["postgres_connections_after_load"] = cur.fetchone()[0]; c.close()
        report["app_pool_config"] = {"pool_size": 3, "max_overflow": 2, "note": "per process; one uvicorn worker"}
        print("   server connections used by the app role:", report["postgres_connections_after_load"])

        print("== generation + SIGTERM mid-job (graceful shutdown), then restart (cold start + recovery)")
        sampler.phase = "shutdown"
        body2 = {**body, "topic": "Shutdown test: delivery process", "brief": "Explain the delivery process from the evidence provided."}
        r = mia.req("POST", "/api/v1/blog/jobs", json=body2, headers={"Idempotency-Key": uuid.uuid4().hex}); assert r.status_code == 202, r.text
        jid2 = r.json()["id"]
        wait(lambda: mia.req("GET", f"/api/v1/blog/jobs/{jid2}").json()["status"] == "RUNNING", 120, "job running")
        t = time.time(); sh("docker", "stop", "-t", "30", names["app"]); report["graceful_stop_seconds"] = round(time.time() - t, 1)
        logs = sh("docker", "logs", names["app"], check=False); report["shutdown_logs"] = [l for l in (logs.stdout + logs.stderr).splitlines() if "shutdown" in l.lower() or "handed back" in l.lower()][-4:]
        code = sh("docker", "inspect", "-f", "{{.State.ExitCode}}", names["app"]).stdout.strip(); report["exit_code_after_sigterm"] = code
        print(f"   stopped in {report['graceful_stop_seconds']}s (exit {code}); {report['shutdown_logs']}")
        t = time.time(); sh("docker", "start", names["app"])
        host_port = sh("docker", "port", names["app"], "10000/tcp").stdout.strip().split(":")[-1]; base = f"http://127.0.0.1:{host_port}"
        wait(lambda: httpx.get(f"{base}/health", timeout=5).status_code == 200, 600, "restart health")
        report["restart_seconds_to_health"] = round(time.time() - t, 1)
        mia.base = base; mia.http = httpx.Client(timeout=900)
        wait(lambda: mia.req("GET", "/api/v1/auth/me").status_code in (200, 401), 120, "api after restart")
        me = mia.req("GET", "/api/v1/auth/me"); report["session_survives_restart"] = me.status_code == 200
        j2 = mia.req("GET", f"/api/v1/blog/jobs/{jid2}").json()
        report["interrupted_job_after_restart"] = {"status": j2["status"], "error_code": j2["error_code"]}
        print("   restart health after", report["restart_seconds_to_health"], "s; session kept:", report["session_survives_restart"], "; job:", report["interrupted_job_after_restart"])
        report["article_survives_restart"] = mia.req("GET", f"/api/v1/blog/drafts/{did}").status_code == 200
        report["image_survives_restart"] = mia.req("GET", f"/api/v1/blog/drafts/{did}/images/0").status_code == 200

        report["peak_memory_mib_overall"] = sampler.peak()
        report["memory_by_phase_peak_mib"] = {p: sampler.peak(p) for p in dict.fromkeys(r[1] for r in sampler.rows)}
        sampler.stop_flag = True
        Path(args.report).write_text(json.dumps(report, indent=2, default=str))
        print("\n== REPORT written to", args.report)
        print(json.dumps({k: report[k] for k in ("startup_seconds_to_health", "idle_memory_mib", "generation_seconds", "generation_peak_memory_mib", "images_export_peak_memory_mib",
                                                  "concurrency_peak_memory_mib", "peak_memory_mib_overall", "postgres_connections_after_load", "graceful_stop_seconds",
                                                  "restart_seconds_to_health")}, indent=2))
    finally:
        if sampler:
            sampler.stop_flag = True
        if not args.keep:
            subprocess.run(["docker", "rm", "-f", *names.values()], capture_output=True)
            if moto_proc:
                moto_proc.terminate()
            subprocess.run(["docker", "network", "rm", net], capture_output=True)


if __name__ == "__main__":
    main()
