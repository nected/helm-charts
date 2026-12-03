#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = ["pyyaml>=5.1"]
# ///
"""
Convert a nected/temporal 0.54.x values file to the 1.x layout
(upstream temporalio/helm-charts 1.8.0 + Nected customizations).

The old chart filled many fields from its own defaults, e.g. the Elasticsearch
index (temporal_visibility_v1_dev), the SQL port and numHistoryShards (512).
This script merges those 0.54.x defaults under your file before converting,
so the output reproduces what the old chart actually deployed. Everything it
does not need to touch is copied as-is.

Usage:
  python3 migrate-values.py temporal-values.yaml                 # writes temporal-values.v1.yaml
  python3 migrate-values.py temporal-values.yaml -o new.yaml     # choose output file
  python3 migrate-values.py temporal-values.yaml --stdout        # print instead of writing
  python3 migrate-values.py temporal-values.yaml --check         # list legacy keys, write nothing
  uv run migrate-values.py temporal-values.yaml                  # no local PyYAML needed

If you install with several -f files, convert each file that holds Temporal
settings; defaults are only filled in for stores and Elasticsearch settings
the file itself defines.

Exit codes: 0 converted / nothing to do, 1 blocking problems (no file
written unless --force), 2 usage or read errors, 3 --check found legacy keys.
"""

import argparse
import copy
import datetime
import os
import sys

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.stderr.write(
        "PyYAML is required: pip install pyyaml   (or run: uv run %s ...)\n" % sys.argv[0]
    )
    sys.exit(2)

# ---------------------------------------------------------------------------
# nected/temporal 0.54.x defaults that affect converted fields.
# Taken from charts/temporal/values.yaml at 0.54.2.
# ---------------------------------------------------------------------------
OLD_STORE_DEFAULTS = {
    "default": {
        "driver": "cassandra",
        "cassandra": {
            "hosts": [], "keyspace": "temporal", "user": "user", "password": "password",
            "existingSecret": "", "replicationFactor": 1,
            "consistency": {"default": {"consistency": "local_quorum",
                                        "serialConsistency": "local_serial"}},
        },
        "sql": {
            "driver": "mysql", "host": "mysql", "port": 3306, "database": "temporal",
            "user": "temporal", "password": "temporal", "existingSecret": "",
            "secretName": "", "maxConns": 20, "maxConnLifetime": "1h",
        },
    },
    "visibility": {
        "driver": "cassandra",
        "cassandra": {
            "hosts": [], "keyspace": "temporal_visibility", "user": "user",
            "password": "password", "existingSecret": "", "replicationFactor": 1,
            "consistency": {"default": {"consistency": "local_quorum",
                                        "serialConsistency": "local_serial"}},
        },
        "sql": {
            "driver": "mysql", "host": "mysql", "port": 3306,
            "database": "temporal_visibility", "user": "temporal", "password": "temporal",
            "existingSecret": "", "secretName": "", "maxConns": 20, "maxConnLifetime": "1h",
        },
    },
}
OLD_ES_DEFAULTS = {
    "enabled": True, "external": False, "host": "elasticsearch-master-headless",
    "scheme": "http", "port": 9200, "version": "v7", "logLevel": "error",
    "username": "", "password": "", "visibilityIndex": "temporal_visibility_v1_dev",
}
OLD_SUBCHART_ENABLED = {"cassandra": True, "elasticsearch": True, "prometheus": True,
                        "grafana": True, "mysql": False, "postgresql": False}
OLD_SCHEMA_DEFAULTS = {"createDatabase": {"enabled": True},
                       "setup": {"enabled": True, "backoffLimit": 100},
                       "update": {"enabled": True, "backoffLimit": 100}}
OLD_NUM_HISTORY_SHARDS = 512

SUPPORTED_SQL_PLUGINS = {"mysql8", "postgres12", "postgres12_pgx"}
# Keys the old chart mapped to something else, or used only on the Helm side.
SQL_CONSUMED = {"driver", "driverName", "pluginName", "host", "port", "connectAddr",
                "connectProtocol", "database", "databaseName", "user", "password",
                "existingSecret", "secretName", "secretKey"}
CASSANDRA_CONSUMED = {"hosts", "port", "password", "existingSecret", "secretKey"}


class Report:
    def __init__(self):
        self.legacy, self.errors, self.warnings, self.notes = [], [], [], []


def deep_merge(base, override):
    """Return base overlaid with override (override wins; dicts merge recursively)."""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def truthy(v):
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "1", "on")
    return bool(v)


def put_secret_fields(src, dst):
    """Carry password / existingSecret / secretKey with the old chart's semantics."""
    if src.get("existingSecret"):
        dst["existingSecret"] = src["existingSecret"]
        if src.get("secretKey"):
            dst["secretKey"] = src["secretKey"]
    elif src.get("password") not in (None, ""):
        dst["password"] = src["password"]


# --------------------------------------------------------------------------- detection
def find_legacy(values):
    """Same checks as templates/zz-nected-legacy-values-guard.yaml."""
    found = []
    server = values.get("server") or {}
    config = server.get("config") or {}
    persistence = config.get("persistence") or {}
    metrics = server.get("metrics") or {}
    schema = values.get("schema") or {}
    for key in ("cassandra", "elasticsearch", "mysql", "postgresql", "prometheus", "grafana"):
        if key in values:
            found.append(key)
    for store in ("default", "visibility"):
        if isinstance(persistence.get(store), dict):
            found.append("server.config.persistence.%s" % store)
    if "additionalStores" in persistence:
        found.append("server.config.persistence.additionalStores")
    if "numHistoryShards" in config:
        found.append("server.config.numHistoryShards")
    if "prometheus" in config:
        found.append("server.config.prometheus")
    for key in ("tags", "excludeTags"):
        if key in metrics:
            found.append("server.metrics.%s" % key)
    for key in ("createDatabase", "setup", "update"):
        if key in schema:
            found.append("schema.%s" % key)
    if "internalFrontend" in server:
        found.append("server.internalFrontend")
    if "sidecarContainers" in server:
        found.append("server.sidecarContainers")
    if isinstance(values.get("imagePullSecrets"), dict):
        found.append("imagePullSecrets (map)")
    return found


# --------------------------------------------------------------------------- conversion
def convert_sql(store, old, create_db, manage_schema, rep):
    driver = old.get("driver") or ""
    if driver not in SUPPORTED_SQL_PLUGINS:
        rep.errors.append(
            "server.config.persistence.%s.sql.driver is %r; chart 1.x supports %s. "
            "Set the right plugin (e.g. postgres12) and re-run."
            % (store, driver, ", ".join(sorted(SUPPORTED_SQL_PLUGINS))))
    new = {"createDatabase": create_db, "manageSchema": manage_schema,
           "pluginName": driver, "driverName": driver,
           "databaseName": old.get("database")}
    if old.get("connectAddr"):
        new["connectAddr"] = old["connectAddr"]
    else:
        new["connectAddr"] = "%s:%s" % (old.get("host"), old.get("port"))
    new["connectProtocol"] = "tcp"
    new["user"] = old.get("user")
    put_secret_fields(old, new)
    for k, v in old.items():  # maxConns, maxIdleConns, maxConnLifetime, tls, connectAttributes, ...
        if k not in SQL_CONSUMED:
            new[k] = copy.deepcopy(v)
    return {"sql": new}


def convert_cassandra(store, old, create_db, manage_schema, rep):
    hosts = old.get("hosts")
    if isinstance(hosts, list):
        hosts = ",".join(str(h) for h in hosts)
    if not hosts:
        rep.errors.append("server.config.persistence.%s.cassandra.hosts is empty; the old chart "
                          "only allowed that with the bundled cassandra sub-chart." % store)
    new = {"createDatabase": create_db, "manageSchema": manage_schema, "hosts": hosts}
    if old.get("port") is not None:
        new["port"] = old["port"]
    put_secret_fields(old, new)
    for k, v in old.items():
        if k not in CASSANDRA_CONSUMED:
            new[k] = copy.deepcopy(v)
    return {"cassandra": new}


def convert_elasticsearch(es, manage_schema):
    new = {"manageSchema": manage_schema, "version": es.get("version"),
           "url": {"scheme": es.get("scheme"), "host": "%s:%s" % (es.get("host"), es.get("port"))},
           "username": es.get("username") or ""}
    put_secret_fields(es, new)
    new["logLevel"] = es.get("logLevel")
    new["indices"] = {"visibility": es.get("visibilityIndex")}
    if es.get("tls"):
        new["tls"] = copy.deepcopy(es["tls"])
    return {"elasticsearch": new}


def convert(values, rep):
    out = copy.deepcopy(values)
    server = out.setdefault("server", {}) or {}
    out["server"] = server
    config = server.setdefault("config", {}) or {}
    server["config"] = config
    old_persistence = config.get("persistence") or {}

    # --- sub-chart toggles (top-level keys) ------------------------------------
    enabled = {}
    for key, default in OLD_SUBCHART_ENABLED.items():
        block = values.get(key)
        enabled[key] = truthy(block.get("enabled", default)) if isinstance(block, dict) else default
        if key == "elasticsearch":
            continue  # handled with the visibility store below
        if enabled[key] and key in ("cassandra", "mysql", "postgresql"):
            rep.errors.append(
                "%s.enabled is true (or unset, and the 0.54.x default was true): this release ran a "
                "bundled %s that chart 1.x no longer ships, so upgrading would delete it. Move the "
                "data to the datastore chart / an external database, point "
                "server.config.persistence at it, set %s.enabled: false and re-run." % (key, key, key))
        elif enabled[key]:
            rep.warnings.append(
                "%s.enabled is true (or unset, and the 0.54.x default was true): the bundled %s is "
                "removed by the upgrade. Deploy it separately if you still need it." % (key, key))
        out.pop(key, None)

    # --- schema toggles ----------------------------------------------------------
    schema = deep_merge(OLD_SCHEMA_DEFAULTS, values.get("schema") or {})
    create_db = truthy(schema["createDatabase"].get("enabled"))
    setup = truthy(schema["setup"].get("enabled"))
    update = truthy(schema["update"].get("enabled"))
    manage_schema = setup or update
    if setup != update:
        rep.warnings.append(
            "schema.setup.enabled=%s but schema.update.enabled=%s: chart 1.x has a single "
            "manageSchema flag, set to %s." % (setup, update, manage_schema))
    new_schema = copy.deepcopy(values.get("schema") or {})
    for k in ("createDatabase", "setup", "update"):
        new_schema.pop(k, None)
    user_setup = (values.get("schema") or {}).get("setup") or {}
    if "backoffLimit" in user_setup:  # the old job read only setup.backoffLimit
        new_schema.setdefault("backoffLimit", user_setup["backoffLimit"])
    if new_schema:
        out["schema"] = new_schema
    else:
        out.pop("schema", None)

    # --- persistence ---------------------------------------------------------------
    datastores = {}
    for store in ("default", "visibility"):
        user_store = old_persistence.get(store)
        if store == "visibility" and (enabled["elasticsearch"] or
                                      truthy((values.get("elasticsearch") or {}).get("external"))):
            es = deep_merge(OLD_ES_DEFAULTS, values.get("elasticsearch") or {})
            if not truthy(es.get("external")):
                rep.errors.append(
                    "elasticsearch.enabled is true without external: true (or unset, and the 0.54.x "
                    "default was true): visibility lived in the bundled Elasticsearch, which the "
                    "upgrade deletes. Point it at an external cluster (elasticsearch.external: true "
                    "+ host) or set elasticsearch.enabled: false to use SQL, then re-run.")
            datastores[store] = convert_elasticsearch(es, manage_schema)
            continue
        if not isinstance(user_store, dict):
            rep.errors.append(
                "server.config.persistence.%s is not set, so the 0.54.x default (driver: cassandra, "
                "hosts: []) applied - only valid with the bundled cassandra sub-chart. Add the "
                "store explicitly and re-run." % store)
            continue
        merged = deep_merge(OLD_STORE_DEFAULTS[store], user_store)
        if enabled["cassandra"] and store == "default":
            merged["driver"] = "cassandra"
        driver = merged.get("driver")
        if driver == "sql":
            datastores[store] = convert_sql(store, merged["sql"], create_db, manage_schema, rep)
        elif driver == "cassandra":
            if store == "visibility":
                rep.errors.append("Cassandra is not supported as the visibility store in chart 1.x; "
                                  "use SQL or Elasticsearch.")
                continue
            datastores[store] = convert_cassandra(store, merged["cassandra"], create_db,
                                                  manage_schema, rep)
        else:
            rep.errors.append("server.config.persistence.%s.driver %r is not sql or cassandra."
                              % (store, driver))
            continue
        if merged.get("faultInjection"):
            datastores[store]["faultInjection"] = copy.deepcopy(merged["faultInjection"])

    for name, ds in (old_persistence.get("additionalStores") or {}).items():
        if name in datastores:
            rep.errors.append("additionalStores.%s clashes with a built-in store name." % name)
        else:
            datastores[name] = copy.deepcopy(ds)

    new_persistence = {
        "defaultStore": old_persistence.get("defaultStore", "default"),
        "visibilityStore": "visibility",
        "numHistoryShards": config.get("numHistoryShards", OLD_NUM_HISTORY_SHARDS),
        "datastores": datastores,
    }
    if "numHistoryShards" not in config:
        rep.notes.append("numHistoryShards was not set; using the 0.54.x default 512. "
                         "Confirm it matches your database - it can never change.")
    for k, v in old_persistence.items():
        if k not in ("default", "visibility", "additionalStores", "defaultStore",
                     "visibilityStore", "numHistoryShards", "datastores"):
            new_persistence[k] = copy.deepcopy(v)
    config["persistence"] = new_persistence
    config.pop("numHistoryShards", None)
    out.pop("elasticsearch", None)  # folded into datastores.visibility above

    # --- metrics ---------------------------------------------------------------------
    metrics = server.get("metrics") or {}
    new_metrics_cfg = copy.deepcopy(config.get("metrics") or {})
    for key in ("tags", "excludeTags"):
        if key in metrics:
            val = metrics.pop(key)
            if val:
                new_metrics_cfg[key] = val
    if "prometheus" in config:
        val = config.pop("prometheus")
        if val:
            new_metrics_cfg["prometheus"] = val
    if new_metrics_cfg:
        config["metrics"] = new_metrics_cfg
    if "metrics" in server and not metrics:
        server.pop("metrics")

    # --- renamed / removed server keys --------------------------------------------------
    if "internalFrontend" in server:
        server["internal-frontend"] = server.pop("internalFrontend")
    if "sidecarContainers" in server:
        sidecars = server.pop("sidecarContainers")
        if sidecars:
            rep.errors.append(
                "server.sidecarContainers is not supported in chart 1.x. Move each container to "
                "server.additionalInitContainers with restartPolicy: Always (native sidecar, "
                "Kubernetes 1.29+), then re-run.")
            server["sidecarContainers"] = sidecars  # keep it visible if --force is used

    # --- imagePullSecrets ------------------------------------------------------------------
    ips = out.get("imagePullSecrets")
    if isinstance(ips, dict):
        if ips:
            rep.errors.append("imagePullSecrets must be a list like [{name: my-secret}]; "
                              "convert your map by hand.")
        else:
            out["imagePullSecrets"] = []

    return out


# --------------------------------------------------------------------------- CLI
def main(argv=None):
    p = argparse.ArgumentParser(
        description="Convert nected/temporal 0.54.x values to the chart 1.x layout.",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("input", help="old values file")
    p.add_argument("-o", "--output", help="output file (default: <input>.v1.yaml)")
    p.add_argument("--stdout", action="store_true", help="print the result instead of writing")
    p.add_argument("--check", action="store_true", help="only list legacy keys; exit 3 if any")
    p.add_argument("--force", action="store_true", help="write output even with blocking problems")
    args = p.parse_args(argv)

    try:
        with open(args.input) as fh:
            values = yaml.safe_load(fh) or {}
    except (OSError, yaml.YAMLError) as exc:
        sys.stderr.write("cannot read %s: %s\n" % (args.input, exc))
        return 2
    if not isinstance(values, dict):
        sys.stderr.write("%s is not a YAML mapping\n" % args.input)
        return 2

    legacy = find_legacy(values)
    if args.check:
        if legacy:
            print("Legacy (0.54.x) keys in %s:" % args.input)
            for k in legacy:
                print("  - " + k)
            return 3
        print("%s already uses the 1.x layout." % args.input)
        return 0
    if not legacy:
        print("%s already uses the 1.x layout; nothing to do." % args.input)
        return 0

    rep = Report()
    result = convert(values, rep)

    for title, items, stream in (("ERROR", rep.errors, sys.stderr),
                                 ("WARNING", rep.warnings, sys.stderr),
                                 ("NOTE", rep.notes, sys.stderr)):
        for msg in items:
            stream.write("%s: %s\n" % (title, msg))
    if rep.errors and not args.force:
        sys.stderr.write("\nNot written: fix the errors above in %s and re-run "
                         "(or use --force to write anyway).\n" % args.input)
        return 1

    header = ("# Converted from %s by migrate-values.py on %s\n"
              "# for nected/temporal 1.x. Comments and YAML anchors from the original are not kept.\n"
              "# Review before use, especially server.config.persistence.\n"
              % (os.path.basename(args.input), datetime.date.today().isoformat()))
    body = yaml.safe_dump(result, sort_keys=False, default_flow_style=False, width=120)
    if args.stdout:
        sys.stdout.write(header + body)
    else:
        out = args.output or os.path.splitext(args.input)[0] + ".v1.yaml"
        with open(out, "w") as fh:
            fh.write(header + body)
        sys.stderr.write("Wrote %s (legacy keys converted: %d)\n" % (out, len(legacy)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
