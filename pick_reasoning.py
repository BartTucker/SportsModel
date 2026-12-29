"""Short, deterministic explanations built only from the boards' model ratings."""
from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo


def _spread_driver(kind, value, home, away, H, A):
    better, other = (home, away) if value >= 0 else (away, home)
    B, O = (H, A) if value >= 0 else (A, H)
    if kind == "offense":
        return f"{better} offense ({B[0]:.1f}) vs {other} offense ({O[0]:.1f})"
    # Lower defensive ratings mean fewer points allowed.
    return f"{better} defense allowing {B[1]:.1f} vs {other} defense {O[1]:.1f}"


def explain_pick(r, home, away, proj, ratings, home_edge, home_label):
    H, A = ratings[home], ratings[away]
    ho, hd = H[:2]
    ao, ad = A[:2]
    basketball = len(H) > 2
    pace = (H[2] + A[2]) / 2 if basketball else None
    scale = pace / 100 if basketball else 1.0
    line = float(r["line"])

    if r["market"] == "Spread":
        margin = proj["exp_margin"]
        if margin > 0:
            model = f"Model makes this {home} by {margin:.1f}"
        elif margin < 0:
            model = f"Model makes this {away} by {abs(margin):.1f}"
        else:
            model = "Model makes this a pick'em"
        picked = home if r["side"] == r["game"].split(" @ ")[1].strip() else away
        first = f"{model}; market has {picked} {line:+g} ({float(r['edge']):.1f}-pt cushion)."

        # Exact decomposition of the home margin into offense, defense and home edge.
        off = scale * (ho - ao) / 2
        deff = scale * (ad - hd) / 2
        factors = [("offense", off), ("defense", deff), ("home", home_edge)]
        kind, value = max(factors[:2] if home_edge == 0 else factors, key=lambda x: abs(x[1]))
        if kind == "home":
            kind2, value2 = max(factors[:2], key=lambda x: abs(x[1]))
            main = f"Biggest factor: {home} {home_label} (+{home_edge:g} pts)"
            driver = _spread_driver(kind2, value2, home, away, H, A)
            candidates = [f"{main}; next: {driver}.", f"{main}."]
        else:
            main = f"Biggest factor: {_spread_driver(kind, value, home, away, H, A)}"
            candidates = [
                f"{main}; includes {home} {home_label} +{home_edge:g}.",
                f"{main}; {home_label} +{home_edge:g}.",
                f"{main}.",
            ]
        if home_edge == 0:
            candidates = [
                f"{main}; neutral site - no home edge.",
                "neutral site - no home edge.",
            ]
    else:
        total = proj["exp_total"]
        first = f"Model total {total:.1f} vs {line:g} ({total - line:+.1f})."

        # Compare each scoring component with the average of this board's rated teams.
        vals = list(ratings.values())
        avg_o = sum(v[0] for v in vals) / len(vals)
        avg_d = sum(v[1] for v in vals) / len(vals)
        avg_pace = sum(v[2] for v in vals) / len(vals) if basketball else None
        base_scale = avg_pace / 100 if basketball else 1.0
        factors = [
            (f"{home} offense", ho, avg_o, base_scale * (ho - avg_o) / 2),
            (f"{away} offense", ao, avg_o, base_scale * (ao - avg_o) / 2),
            (f"{home} defense (points allowed)", hd, avg_d, base_scale * (hd - avg_d) / 2),
            (f"{away} defense (points allowed)", ad, avg_d, base_scale * (ad - avg_d) / 2),
        ]
        if basketball:
            factors.append(("pace", pace, avg_pace, (scale - base_scale) * (ho + ao + hd + ad) / 2))
        direction = 1 if r["side"] == "Over" else -1
        supporting = [f for f in factors if f[2] is not None and f[3] * direction > 0]
        if supporting:
            label, rating, avg, value = max(supporting, key=lambda f: f[3] * direction)
        else:
            label, rating, avg, value = max(factors, key=lambda f: abs(f[3]))

        effect = "raising" if value > 0 else "lowering" if value < 0 else "affecting"
        if label == "pace":
            main = f"Biggest factor {effect} scoring: pace of {rating:.1f} possessions vs {avg:.1f} average"
            candidates = [main + "."]
        else:
            if "defense" in label:
                team = label.split(" defense")[0]
                main = f"Biggest factor {effect} scoring: {team} defense allows {rating:.1f} vs {avg:.1f} average"
            else:
                main = f"Biggest factor {effect} scoring: {label} ({rating:.1f} vs {avg:.1f} average)"
            candidates = [main + "."]
            if basketball:
                candidates.insert(0, f"{main}; pace is {pace:.1f} possessions.")

    chosen = [f"{first} {c}" for c in candidates if len(f"{first} {c}") <= 200]
    text = chosen[0] if chosen else first
    if len(text) > 200:
        text = text[:199].rstrip() + "…"
    # The record page splits the pick log on commas; keep notes comma-free.
    return text.replace(",", " ").replace('"', "'").replace("\n", " ").replace("\r", " ")


def why_html(r):
    why = r.get("why")
    return f'<div class="why">{escape(str(why))}</div>' if why else ""


def start_time_html(r):
    """Return the game's Eastern start time for a board card, or nothing if unavailable."""
    value = r.get("event_start_time")
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(ZoneInfo("America/New_York"))
    except (ValueError, TypeError, OverflowError):
        return ""
    hour = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    label = f"{dt.strftime('%a %b')} {dt.day} · {hour}:{dt.minute:02d} {ampm} ET"
    return " · " + escape(label)
