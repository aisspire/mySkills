"""高德 Web 服务。标准输入接收一个 JSON 对象，标准输出返回可核对的结果。"""
import argparse
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener


class Failure(Exception):
    pass


def load_key():
    """非空环境变量优先。只解析技能目录内的单行赋值，不执行 shell。"""
    key = os.getenv("AMAP_API_KEY", "").strip()
    if key:
        return key
    path = Path(__file__).resolve().parents[1] / ".env"
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        raise Failure("unreadable_dotenv") from None
    for line in lines:
        match = re.fullmatch(r"\s*(?:export\s+)?AMAP_API_KEY\s*=\s*(.*)", line)
        if not match:
            continue
        value = re.fullmatch(r"""(["']?)([a-zA-Z0-9_.-]*)\1\s*(?:#.*)?""", match[1])
        if not value:
            raise Failure("invalid_dotenv_key")
        key = value[2]
    return key


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Failure("redirect_refused")


class Client:
    def __init__(self, key, opener=None):
        self.key = key
        self.opener = opener or build_opener(NoRedirect())
        self.cache = {}
        self.calls = 0
        self.last = 0

    def get(self, path, **params):
        if not self.key:
            raise Failure("missing_AMAP_API_KEY")
        query = path + "?" + urlencode(sorted(params.items()))
        if query in self.cache:
            return self.cache[query]
        url = "https://restapi.amap.com" + query + "&" + urlencode({"key": self.key})
        for attempt in range(2):
            time.sleep(max(0, self.last + 0.4 - time.monotonic()))
            self.last = time.monotonic()
            self.calls += 1
            try:
                with self.opener.open(url, timeout=8) as response:
                    data = json.loads(response.read(4_000_000))
            except HTTPError as exc:
                if attempt or exc.code not in (502, 503, 504):
                    raise Failure(f"http_{exc.code}") from None
            except (ValueError, RecursionError):
                raise Failure("invalid_response") from None
            except OSError:
                if attempt:
                    raise Failure("network_error") from None
            else:
                if not isinstance(data, dict):
                    raise Failure("invalid_response")
                if str(data.get("status")) != "1":
                    code = str(data.get("infocode"))
                    raise Failure("amap_" + (code if re.fullmatch(r"[0-9]{5}", code) else "error"))
                self.cache[query] = data
                return data
            time.sleep(1)


def text(value, limit=80):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise ValueError
    return value.strip()


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError
    return value


def coord(value):
    raw = text(value)
    if not re.fullmatch(r"-?\d{1,3}(?:\.\d{1,6})?,-?\d{1,2}(?:\.\d{1,6})?", raw):
        raise ValueError
    x, y = map(float, raw.split(","))
    if abs(x) > 180 or abs(y) > 90:
        raise ValueError
    return raw


def records(value):
    if isinstance(value, dict):
        return [value] if value else []
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return n if math.isfinite(n) and n >= 0 else None


def places(client, request):
    action = request["action"]
    city = text(request["city"])
    if action == "geo":
        path = "/v3/geocode/geo"
        data = client.get(path, address=text(request["address"]), city=city)
        items = records(data.get("geocodes"))
    else:
        path = "/v5/place/" + action
        params = dict(region=city, city_limit="true",
                      page_size=integer(request.get("size", 10), 1, 25),
                      page_num=integer(request.get("page", 1), 1, 100))
        if "types" in request:
            types = text(request["types"])
            if not re.fullmatch(r"[0-9]{6}(?:\|[0-9]{6})*", types):
                raise ValueError
            params["types"] = types
        else:
            params["keywords"] = text(request["keywords"])
        if action == "around":
            params.update(location=coord(request["location"]),
                          radius=integer(request.get("radius", 1000), 1, 50000))
        data = client.get(path, **params)
        items = records(data.get("pois"))
    hits = []
    for item in items:
        hits.append({k: item[k] for k in (
            "id", "name", "formatted_address", "address", "level", "city", "cityname",
            "district", "adname", "adcode", "location", "type", "distance"
        ) if isinstance(item.get(k), str) and item[k]})
    return dict(endpoint=path, status="ok" if hits else "empty", items=hits)


def route_params(origin, target, city):
    mode = target.get("mode", "transit")
    params = dict(origin=coord(origin), destination=coord(target["location"]))
    if mode == "transit":
        params.update(city=text(city), extensions="all", strategy=0)
        if "cityd" in target:
            params["cityd"] = text(target["cityd"])
        if "departure" in target:
            dt = datetime.strptime(text(target["departure"]), "%Y-%m-%d %H:%M")
            params.update(date=dt.date().isoformat(), time=dt.strftime("%H:%M"))
        return "/v3/direction/transit/integrated", params
    if mode not in ("walking", "driving", "bicycling") or "departure" in target:
        raise ValueError
    return "/v5/direction/" + mode, dict(params, show_fields="cost")


def route(client, path, params):
    data = client.get(path, **params)
    transit = path.endswith("integrated")
    options = []
    for route_data in records(data.get("route")):
        for option in records(route_data.get("transits" if transit else "paths")):
            cost = option.get("cost")
            # 骑行的总耗时可能直接位于 path，只有分段才含 cost。
            seconds = number(option.get("duration"))
            if seconds is None and not transit and isinstance(cost, dict):
                seconds = number(cost.get("duration"))
            if not seconds:
                continue
            result = dict(seconds=seconds, distance_m=number(option.get("distance")))
            if transit:
                legs = []
                for segment in records(option.get("segments")):
                    for bus in records(segment.get("bus")):
                        lines = records(bus.get("buslines"))
                        if lines:
                            legs.append(lines[0].get("name"))
                result.update(lines=legs, transfers=len(legs)-1 if legs else None,
                              walking_m=number(option.get("walking_distance")), fare=number(cost))
            options.append(result)
    if not options:
        return dict(endpoint=path, status="empty")
    return dict(endpoint=path, status="ok", **min(options, key=lambda x: x["seconds"]))


def comparison(client, request):
    origins, targets = request["origins"], request["targets"]
    if not isinstance(origins, list) or not isinstance(targets, list):
        raise ValueError
    integer(len(origins) * len(targets), 1, 24)
    city = request.get("city")
    # 先验证整批输入，避免因后续坐标错误浪费前面的配额。
    plan = []
    for origin in origins:
        tasks = []
        for target in targets:
            path, params = route_params(origin["location"], target, city)
            tasks.append((text(target["name"]), integer(target.get("weight", 1), 1, 10),
                          integer(target.get("max_minutes", 1440), 1, 1440), path, params))
        plan.append((text(origin["name"]), tasks))

    rows = []
    for name, tasks in plan:
        details, total, weight_sum = [], 0, 0
        for label, weight, limit, path, params in tasks:
            info = route(client, path, params)
            if info["status"] == "ok":
                total += weight * info["seconds"]
                weight_sum += weight
                info["over_limit"] = info["seconds"] > limit * 60
            details.append(dict(target=label, weight=weight, **info))
        complete = all(d["status"] == "ok" for d in details)
        eligible = complete and not any(d["over_limit"] for d in details)
        rows.append(dict(name=name, routes=details, eligible=eligible,
                         weighted_minutes=round(total / weight_sum / 60, 2) if complete else None))
    rows.sort(key=lambda r: (not r["eligible"], r["weighted_minutes"] is None, r["weighted_minutes"]))
    return dict(status="ok" if all(r["weighted_minutes"] is not None for r in rows)
                else "partial", items=rows)


def execute(client, request):
    if not isinstance(request, dict) or not isinstance(request.get("action"), str):
        raise ValueError
    action = request["action"]
    if action in ("geo", "around", "text"):
        if "types" in request and "keywords" in request:
            raise ValueError
        return places(client, request)
    if action == "route":
        return route(client, *route_params(request["origin"], request, request.get("city")))
    if action == "compare":
        return comparison(client, request)
    raise ValueError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="检查是否已配置高德 Key，不联网")
    args = parser.parse_args()
    try:
        key = load_key()
    except Failure as exc:
        print(json.dumps({"configured": False, "status": "error", "reason": str(exc)}))
        return 1
    if args.check:
        print(json.dumps({"configured": bool(key)}))
        return 0
    client = Client(key)
    try:
        result = execute(client, json.load(sys.stdin))
    except Failure as exc:
        result = dict(status="error", reason=str(exc))
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
        result = dict(status="error", reason="invalid_input_or_schema")
    result.update(source="AMap", calls=client.calls, checked_at=datetime.now(timezone.utc).isoformat())
    output = json.dumps(result, ensure_ascii=False)
    print(output.replace(key, "[redacted]") if len(key) >= 8 else output)
    return int(result["status"] == "error")


if __name__ == "__main__":
    sys.exit(main())
