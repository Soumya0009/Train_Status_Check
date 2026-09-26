import os
import sys
import requests


def get_pnr_status(pnr: str) -> dict:
    """
    Fetch PNR status from RapidAPI's IRCTC endpoint.
    Returns a dict like:
        {"success": True, "train_name": "...", "chart_prepared": False, "passengers": [...], "raw": {...}}
    or on failure:
        {"success": False, "error": "..."}
    """
    api_key = os.environ.get("RAPIDAPI_KEY")
    if not api_key:
        return {"success": False, "error": "RAPIDAPI_KEY not set in environment"}

    # NOTE: the URL host and the x-rapidapi-host header can differ.
    # RapidAPI routes/checks subscriptions based on the x-rapidapi-host header,
    # not the domain in the URL — so this header must exactly match the API
    # you're actually subscribed to.
    url = f"https://irctc1.p.rapidapi.com/getPNRStatus/{pnr}"
    headers = {
        "x-rapidapi-key": api_key,
        "x-rapidapi-host": "irctc-indian-railway-pnr-status.p.rapidapi.com",
    }

    try:
        response = requests.get(url, headers=headers, timeout=15)
    except requests.RequestException as e:
        return {"success": False, "error": f"Request failed: {e}"}

    if response.status_code != 200:
        return {"success": False, "error": f"HTTP {response.status_code}: {response.text[:200]}"}

    try:
        payload = response.json()
    except ValueError as e:
        return {"success": False, "error": f"Response was not valid JSON: {e}"}

    # The API can return HTTP 200 but still flag the request as unsuccessful,
    # e.g. {"success": false, "message": "FLUSHED PNR / PNR NOT YET GENERATED"}
    if not payload.get("success", True):
        return {"success": False, "error": payload.get("message", "Unknown API error")}

    data = payload.get("data")
    if not data:
        return {"success": False, "error": f"Unexpected response shape: {payload}"}

    # Build passenger status list
    passengers = []
    for p in data.get("passengerList", []):
        passengers.append({
            "coach": p.get("bookingCoachId"),
            "berth": p.get("bookingBerthNo"),
            "booking_status": p.get("bookingStatus"),                 # e.g. "WL"
            "booking_status_details": p.get("bookingStatusDetails"),  # e.g. "WL/8"
            "current_status": p.get("currentStatus"),                 # e.g. "CAN", "CNF", "RAC", "WL"
            "current_status_details": p.get("currentStatusDetails"),  # e.g. "RAC/7"
            "current_coach": p.get("currentCoachId"),
            "current_berth": p.get("currentBerthNo"),
        })

    return {
        "success": True,
        "pnr_number": data.get("pnrNumber"),
        "train_name": data.get("trainName"),
        "train_no": data.get("trainNumber"),
        "date_of_journey": data.get("dateOfJourney"),
        "from_station": data.get("sourceStation"),
        "to_station": data.get("destinationStation"),
        "journey_class": data.get("journeyClass"),
        "chart_status": data.get("chartStatus"),
        "chart_prepared": data.get("chartStatus") != "Chart Not Prepared",
        "booking_fare": data.get("bookingFare"),
        "passengers": passengers,
        "raw": data,  # keep full payload in case you need more fields later
    }


def is_final_state(result: dict) -> bool:
    """
    True once there's nothing left to watch for:
      - every passenger is fully confirmed (CNF), or
      - the booking is cancelled (CAN) — no point keeping the daily check running.
    False while any passenger is still WL (waitlisted) or RAC.
    """
    if not result.get("success"):
        return False  # keep retrying on errors / not-yet-generated PNRs
    statuses = {p.get("current_status") for p in result.get("passengers", [])}
    if not statuses:
        return False
    watchable = {"WL", "RAC"}
    return statuses.isdisjoint(watchable)


def format_email_body(pnr: str, result: dict) -> str:
    if not result.get("success"):
        return f"PNR {pnr}: could not fetch status.\n\nError: {result.get('error')}"

    lines = [
        f"PNR: {result.get('pnr_number')}",
        f"Train: {result.get('train_name')} ({result.get('train_no')})",
        f"Date of Journey: {result.get('date_of_journey')}",
        f"From -> To: {result.get('from_station')} -> {result.get('to_station')}",
        f"Class: {result.get('journey_class')}",
        f"Chart Status: {result.get('chart_status')}",
        f"Fare: {result.get('booking_fare')}",
        "",
        "Passengers:",
    ]
    for i, p in enumerate(result.get("passengers", []), start=1):
        lines.append(
            f"  {i}. Booking: {p.get('booking_status_details')}"
            f"  ->  Current: {p.get('current_status_details')}"
        )

    if is_final_state(result):
        lines.append("")
        lines.append("Status is final — daily checks will now stop.")

    return "\n".join(lines)


if __name__ == "__main__":
    # local manual test: falls back to a prompt if PNR_NUMBER isn't set
    # (in GitHub Actions, PNR_NUMBER is always passed in as an env var)
    pnr = os.environ.get("PNR_NUMBER") or input("Enter PNR: ")
    result = get_pnr_status(pnr)
    print(result)

    body = format_email_body(pnr, result)
    print("\n--- Email body ---\n" + body)

    # When running inside GitHub Actions, expose values to later workflow steps
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        # Multi-line strings need this delimiter format in GITHUB_OUTPUT
        with open(github_output, "a") as f:
            f.write("email_body<<EOF\n")
            f.write(body + "\n")
            f.write("EOF\n")
            f.write(f"is_final={'true' if is_final_state(result) else 'false'}\n")
            status_word = "CONFIRMED/FINAL" if is_final_state(result) else "Pending"
            f.write(f"subject=PNR {pnr} status: {status_word}\n")