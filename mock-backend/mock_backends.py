#!/usr/bin/env python3
"""Mock SAILS + Prometheus backends for GLAPP MAPE (v2026 branch).

Serves the endpoints ch.uzh.glapp.MainLoop / SailsRetriever / PrometheusRetriever
call, with response shapes matching the real gla-sails controllers and the
Prometheus HTTP API (as parsed by the Gson DTOs in ch.uzh.glapp.model).

Run from the repository root:  python mock-backend/mock_backends.py
Then, in another terminal:     java -jar target/mainloop-jar-with-dependencies.jar

Requires config.txt:
    sailsServerIP=127.0.0.1
    suppressActionToSails=true
    prometheusServerIP=127.0.0.1
"""

import json
import math
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

SAILS_PORT = 1337
PROM_PORT = 19090
PROM_IP = "127.0.0.1"

APP_ID = "app0001"
ORGAN_ID = "organ0001"
RULE_METRIC = "container_cpu_usage_seconds_total"  # >= 11 chars (MapeUtils substring(0,11))
RULE_THRESHOLD = "10"   # operator "1" (greater-than): violation when metric < threshold
RULE_WEIGHT = "1"

PROVIDERS = ["amazonec2", "digitalocean", "azure", "google"]
REGIONS = ["us", "eu", "asia"]
TIERS = ["1", "2", "3"]

CELLS = [
    {"id": "cell0001", "container_id": "c10000000000000000000001",
     "provider": "amazonec2", "region": "us", "tier": "2", "host_name": "AWS-01"},
    {"id": "cell0002", "container_id": "c10000000000000000000002",
     "provider": "digitalocean", "region": "eu", "tier": "1", "host_name": "DO-01"},
    {"id": "cell0003", "container_id": "c10000000000000000000003",
     "provider": "azure", "region": "asia", "tier": "1", "host_name": "AZ-01"},
]

_request_counter = 0
_counter_lock = threading.Lock()


def next_counter():
    global _request_counter
    with _counter_lock:
        _request_counter += 1
        return _request_counter


def host_labels(provider, region, tier):
    return {
        "provider": provider, "region": region, "tier": tier,
        "operatingsystem": "coreos", "kernelversion": "4.4.19-boot2docker",
        "storagedriver": "overlay2", "executiondriver": "native-0.2",
    }


def sails_cell(c):
    return {
        "id": c["id"],
        "container_id": c["container_id"],
        "isProxy": False,
        "organ_id": {
            "id": ORGAN_ID, "name": "voting", "originalName": "voting",
            "image": "clabs/voting-app", "application_id": APP_ID,
            "ready": True, "environment": [], "ports": [], "expose": [],
            "volumes": [], "volumes_from": [], "labels": [],
        },
        "host": {
            "id": "host-" + c["id"], "name": c["host_name"], "ip": "10.0.0." + c["id"][-1],
            "status": "active",
            "labels": host_labels(c["provider"], c["region"], c["tier"]),
        },
        "environment": [],
        "published_port": "80",
        "createdAt": "2016-06-01T12:00:00.000Z",
        "updatedAt": "2016-06-01T12:00:00.000Z",
    }


def sails_host(provider, region, tier):
    name = "%s-%s-%s" % (provider, region, tier)
    return {
        "id": "host-" + name,
        "name": name,
        "ip": "10.1.%d.%d" % (PROVIDERS.index(provider), REGIONS.index(region) * 10 + int(tier)),
        "status": "active",
        "containers": "1",
        "reservedCPUs": "1",
        "reservedMemory": "1048576000",
        "labels": host_labels(provider, region, tier),
        "serverVersion": "1.11",
        "createdAt": "2016-06-01T12:00:00.000Z",
        "updatedAt": "2016-06-01T12:00:00.000Z",
    }


def prometheus_url_payload():
    """MAPE parses this with str.substring(21, len-8) (SailsRetriever.java:53).

    Build a 38-char payload whose slice [21, 30) is exactly PROM_IP.
    """
    prefix = '{"prometheusUrl":'
    prefix += " " * (21 - len(prefix) - 1) + '"'   # pad to exactly 21 chars
    suffix = '"      }'                             # 8 chars
    payload = prefix + PROM_IP + suffix
    assert len(prefix) == 21, len(prefix)
    assert len(suffix) == 8, len(suffix)
    assert payload[21:len(payload) - 8] == PROM_IP
    assert len(payload) == 21 + len(PROM_IP) + 8
    return payload


def load_cost_gauges():
    gauges = {}
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cost", "metrics")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"^(cost_\S+)\s+([-+0-9.eE]+)\s*$", line.strip())
                if m:
                    gauges[m.group(1)] = m.group(2)
    except OSError:
        pass
    return gauges


COST_GAUGES = load_cost_gauges()


def metric_value_for(query):
    """Deterministic-ish CPU rate values below RULE_THRESHOLD -> rule violated."""
    n = next_counter()
    base = 2.5 + 0.3 * math.sin(n / 7.0)
    return base


class SailsHandler(BaseHTTPRequestHandler):
    server_version = "MockSails/0.1"

    def log_message(self, format, *args):
        sys.stderr.write("[sails-mock] %s - %s\n" % (self.address_string(), format % args))

    def _send(self, obj, raw=None):
        body = raw.encode("utf-8") if raw is not None else json.dumps(obj).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/host/getPrometheusUrl":
            # raw string: MAPE slices it with substring(21, len-8)
            self._send(None, raw=prometheus_url_payload())
        elif path == "/application/getAppInfo":
            self._send({"apps": [{
                "id": APP_ID, "name": "voting-app", "status": "deployed",
                "owner": "mock-user", "gitUrl": "https://example.invalid/voting-app.git",
                "createdAt": "2016-06-01T12:00:00.000Z",
                "updatedAt": "2016-06-01T12:00:00.000Z",
            }]})
        elif path == "/policy":
            app_id = qs.get("app_id", [APP_ID])[0]
            self._send({"rules": [{
                "id": "rule0001",
                "application_id": app_id,
                "metric": RULE_METRIC,
                "operator": "1",          # 1 = greater-than; violation when value < threshold
                "value": RULE_THRESHOLD,
                "weight": RULE_WEIGHT,
                "organs": [{"id": ORGAN_ID, "name": "voting", "image": "clabs/voting-app"}],
                "createdAt": "2016-06-01T12:00:00.000Z",
                "updatedAt": "2016-06-01T12:00:00.000Z",
            }]})
        elif path == "/application/getCellInfo":
            self._send({"cells": [sails_cell(c) for c in CELLS]})
        elif path == "/host/infoMape":
            hosts = [sails_host(p, r, t) for p in PROVIDERS for r in REGIONS for t in TIERS]
            self._send({"hosts": hosts})
        else:
            self.send_error(404, "unknown mock endpoint %s" % path)


class PrometheusHandler(BaseHTTPRequestHandler):
    server_version = "MockPrometheus/0.1"

    def log_message(self, format, *args):
        sys.stderr.write("[prom-mock] %s - %s\n" % (self.address_string(), format % args))

    def _send(self, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        query = qs.get("query", [""])[0]
        now = int(time.time())

        if parsed.path == "/api/v1/query_range":
            value = metric_value_for(query)
            ts = now
            values = [[str(ts - 2 * i), "%.4f" % (value + 0.01 * i)] for i in range(3)]
            self._send({
                "status": "success",
                "data": {
                    "resultType": "matrix",
                    "result": [{
                        "metric": {"id": "/docker/mock", "job": "mock", "instance": "127.0.0.1:19090"},
                        "values": values,
                    }],
                },
            })
        elif parsed.path == "/api/v1/query":
            gauge = COST_GAUGES.get(query, "1.0")
            self._send({
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [{
                        "metric": {"job": "mock-cost"},
                        "value": [str(now), gauge],
                    }],
                },
            })
        else:
            self.send_error(404, "unknown mock endpoint %s" % parsed.path)


def serve(port, handler):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    httpd.serve_forever()


def main():
    print("mock SAILS       -> http://127.0.0.1:%d" % SAILS_PORT)
    print("mock Prometheus  -> http://127.0.0.1:%d" % PROM_PORT)
    print("cost gauges loaded: %d" % len(COST_GAUGES))
    print("rule: %s operator=1 threshold=%s weight=%s (cells violate when value < threshold)"
          % (RULE_METRIC, RULE_THRESHOLD, RULE_WEIGHT))
    t1 = threading.Thread(target=serve, args=(SAILS_PORT, SailsHandler), daemon=True)
    t2 = threading.Thread(target=serve, args=(PROM_PORT, PrometheusHandler), daemon=True)
    t1.start()
    t2.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\nshutting down")


if __name__ == "__main__":
    main()