from verify_detours import call

URL = "http://localhost:8000"

JOURNEYS = [
    ("Dallas, TX", "Houston, TX"),
    ("Oklahoma City, OK", "Memphis, TN"),
]

passed = 0

for start, finish in JOURNEYS:
    status, data, elapsed = call(URL, start, finish, 10.0)

    print(f"\n{'=' * 60}")
    print(f"{start} -> {finish}")
    print(f"HTTP: {status}")
    print(f"Response time: {elapsed:.0f} ms")

    if status != 200:
        print("FAILED:", data)
        continue

    summary = data.get("summary", {})
    metadata = data.get("metadata", {})
    detour = metadata.get("detour", {})

    print("Fuel stops:", summary.get("en_route_stop_count"))
    print("Total fuel cost: $", summary.get("total_fuel_cost"))
    print("Detour enabled:", detour.get("enabled"))
    print("Evaluated candidates:", detour.get("evaluated"))
    print("Degraded:", metadata.get("degraded"))

    for stop in data.get("fuel_stops", []):
        print(
            f"Stop {stop['sequence']}: "
            f"{stop['station']['name']} - "
            f"{stop['station']['city']}, {stop['station']['state']}"
        )
        print("  Extra miles:", stop.get("detour", {}).get("extra_miles"))

    if detour.get("enabled") and metadata.get("degraded") is False:
        passed += 1
        print("RESULT: PASS")
    else:
        print("RESULT: CHECK")

print(f"\nDEMO RESULT: {passed}/{len(JOURNEYS)} passed")
