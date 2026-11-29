"""Build an isolated hunt config from the owner's config.yaml.

Usage: make_config.py <src config.yaml> <dst> [--sandbox local|aio] [--proxy http://127.0.0.1:8199]
Adds models routed through hunt/llm_proxy.py (hunt-economy, hunt-pro, hunt-fake)
and keeps every api_key as the original ``$ENV`` reference, so no secret is written.
"""
import argparse
import copy

import yaml

ap = argparse.ArgumentParser()
ap.add_argument("src")
ap.add_argument("dst")
ap.add_argument("--sandbox", default="local")
ap.add_argument("--proxy", default="http://127.0.0.1:8199")
ap.add_argument("--host-bash", action="store_true")
a = ap.parse_args()
c = yaml.safe_load(open(a.src))
by_name = {m["name"]: m for m in c["models"]}
for name, src, base in (("hunt-economy", "deepseek-v4-1-flash-economy", "/real"), ("hunt-pro", "deepseek-v4-pro", "/real"), ("hunt-fake", "deepseek-v4-1-flash-economy", "/fake")):
    m = copy.deepcopy(by_name[src])
    m["name"], m["display_name"], m["api_base"] = name, name, a.proxy + base
    m["max_retries"] = 2
    # Real proxied models go first (the first model is the default for title,
    # memory and summarization); the fake model goes last.
    if name == "hunt-fake":
        c["models"].append(m)
    else:
        c["models"].insert(0 if name == "hunt-economy" else 1, m)
for m in c["models"]:
    assert str(m.get("api_key", "$")).startswith("$"), "literal key in config; refuse to copy"
if a.sandbox == "aio":
    c["sandbox"] = {**c["sandbox"], "use": "deerflow.community.aio_sandbox:AioSandboxProvider",
                    "image": "enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:1.11.0",
                    "container_prefix": "dfhunt-aio", "idle_timeout": 600}
else:
    c["sandbox"]["allow_host_bash"] = bool(a.host_bash)
# Keep knowledge tools out: their RAGFlow backend is not running here.
c["tools"] = [t for t in c["tools"] if t.get("group") != "knowledge"]
yaml.safe_dump(c, open(a.dst, "w"), sort_keys=False, allow_unicode=True)
print("wrote", a.dst)
