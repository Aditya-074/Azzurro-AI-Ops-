"""Deterministic + optional-AI rules engine for CBIT Hotel Operations."""

from dataclasses import dataclass
import json
import re
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

ROOM_TYPE_RANK = {"single": 1, "double": 2, "family": 3}

VALID_TOPICS = (
    "room_problem",
    "noise",
    "late_arrival",
    "early_checkin",
    "refund",
    "lost_property",
    "safety",
    "question",
)


def parse_hotel_minutes(hotel_time: Optional[str]) -> Optional[int]:
    """Convert 'HH:MM' or ISO timestamp containing HH:MM to minutes since midnight."""
    if not hotel_time:
        return None
    match = re.search(r"(\d{1,2}):(\d{2})", str(hotel_time))
    if not match:
        return None
    hours, mins = int(match.group(1)), int(match.group(2))
    return hours * 60 + mins


def room_type_from_number(room_number: int) -> str:
    last_digit = room_number % 10
    if last_digit in (1, 2):
        return "single"
    if last_digit in (3, 4):
        return "double"
    return "family"


@dataclass
class MessageAnalysis:
    topics: List[str]
    escalate: bool
    reply_text: str
    needs_repair: bool
    is_urgent_safety: bool
    confidence_note: str = "rule-based"


def score_room_for_booking(
    room: Dict[str, Any],
    booking: Dict[str, Any],
    all_bookings: Optional[List[Dict[str, Any]]] = None,
    broken_rooms: Optional[set] = None,
) -> Optional[Tuple[int, str]]:
    """
    Return (score, reason) if `room` is suitable for `booking`, or None if invalid.
    Higher score = better match.
    """
    broken_rooms = broken_rooms or set()
    room_num = int(room["room"])
    floor = int(room.get("floor", room_num // 100))
    room_type = str(room.get("type") or room_type_from_number(room_num)).lower()
    booked_type = str(booking.get("room_type", "single")).lower()

    # Must be free, clean, no cleaner inside, and not awaiting repair
    if room.get("occupied_by"):
        return None
    if not room.get("clean", False):
        return None
    if room.get("cleaner_inside", False):
        return None
    if room_num in broken_rooms:
        return None

    comment = str(booking.get("comment") or "").lower()
    booked_type = str(booking.get("room_type") or "").lower()
    unknown_type = booked_type not in ROOM_TYPE_RANK
    if unknown_type:
        # /bookings can be stale for same-hour bookings: pick the largest room (and prefer Floor 1)
        # so the guest is never rejected for a room being too small.
        booked_type = "family"

    # Check if guest comment requests a bigger room / bed
    r_rank = ROOM_TYPE_RANK[room_type]
    b_rank = ROOM_TYPE_RANK[booked_type]
    if any(
        kw in comment
        for kw in (
            "bigger bed",
            "larger bed",
            "bigger room",
            "larger room",
            "sister is joining",
            "friend is joining",
            "partner is joining",
            "joining me",
            "extra guest",
            "two beds",
            "double bed",
        )
    ):
        b_rank = max(b_rank, min(3, ROOM_TYPE_RANK[booked_type] + 1))

    # Never give a smaller room than booked/requested
    if r_rank < b_rank:
        return None

    step_free = bool(booking.get("step_free", False)) or any(
        kw in comment for kw in ("step free", "step-free", "wheelchair", "mobility", "no stairs")
    )

    # Hard rule: step_free must be on floor 1
    if step_free and floor != 1:
        return None

    score = 100
    reasons: List[str] = []

    if unknown_type and floor == 1:
        score += 20
        reasons.append("stale-booking safe floor 1")
    elif not step_free and floor == 1 and not any(
        kw in comment for kw in ("ground floor", "first floor", "floor 1", "low floor")
    ):
        # Preserve Floor 1 rooms for step-free / wheelchair guests
        score -= 35

    # Prefer exact room size match so we don't waste larger rooms unnecessarily
    if r_rank == b_rank:
        score += 30
        reasons.append("exact type")
    else:
        # Slight penalty per tier upgraded
        score -= (r_rank - b_rank) * 12
        reasons.append(f"upgrade ({booked_type}->{room_type})")

    # Comment-based floor preferences
    if any(kw in comment for kw in ("ground floor", "first floor", "floor 1", "low floor")):
        if floor == 1:
            score += 40
            reasons.append("floor 1 preference")
        else:
            score -= 30
    elif any(kw in comment for kw in ("top floor", "highest floor", "high floor", "upper floor")):
        score += floor * 12
        if floor == 4:
            reasons.append("top floor preference")
    else:
        # Explicit floor number like "floor 3 or higher" vs exact "floor 3"
        floor_min_match = re.search(
            r"(?:floor\s*(\d)|(\d)(?:st|nd|rd|th)\s*floor)\s*(?:or\s*(?:higher|above)|\+)",
            comment,
        )
        floor_match = re.search(r"(?:floor\s*(\d)|(\d)(?:st|nd|rd|th)\s*floor)", comment)
        if floor_min_match:
            min_floor = int(floor_min_match.group(1) or floor_min_match.group(2))
            if floor >= min_floor:
                score += 80
                reasons.append(f"floor >= {min_floor}")
            else:
                score -= 80
        elif floor_match:
            wanted_floor = int(floor_match.group(1) or floor_match.group(2))
            if floor == wanted_floor:
                score += 45
                reasons.append(f"requested floor {wanted_floor}")
            else:
                score -= 25

    # Quiet / away from lift / stairs
    if any(kw in comment for kw in ("quiet", "peaceful", "away from elevator", "away from lift", "away from stairs")):
        # Higher floors and rooms not ending in 1 (often near lift/stairs) get a boost
        score += floor * 6
        if room_num % 10 != 1:
            score += 10
        reasons.append("quiet placement")

    # Near another guest / family / together
    if all_bookings and any(kw in comment for kw in ("near ", "next to", "adjoining", "same floor", "together")):
        for other in all_bookings:
            if other.get("booking_id") == booking.get("booking_id"):
                continue
            other_room = other.get("room")
            other_name = str(other.get("guest", "")).lower().split()
            if other_room and any(part in comment for part in other_name if len(part) > 2):
                other_floor = int(other_room) // 100
                if floor == other_floor:
                    score += 50
                    reasons.append(f"same floor as {other.get('guest')}")
                if abs(int(other_room) - room_num) == 1:
                    score += 25
                    reasons.append("adjacent room")

    # Children / cot / crib
    children = int(booking.get("children") or 0)
    if children > 0 and r_rank >= 2:
        score += 5

    # Small deterministic tie-breaker
    score -= (room_num % 100) * 0.01
    return int(score), ", ".join(reasons) if reasons else "available"


def pick_best_room(
    rooms: List[Dict[str, Any]],
    booking: Dict[str, Any],
    all_bookings: Optional[List[Dict[str, Any]]] = None,
    broken_rooms: Optional[set] = None,
    reserved_rooms: Optional[set] = None,
) -> Optional[Tuple[int, str]]:
    """Select the highest-scoring suitable room not already reserved."""
    reserved_rooms = reserved_rooms or set()
    best: Optional[Tuple[int, int, str]] = None
    for room in rooms:
        r_num = int(room["room"])
        if r_num in reserved_rooms:
            continue
        scored = score_room_for_booking(room, booking, all_bookings, broken_rooms)
        if scored is None:
            continue
        s_val, reason = scored
        if best is None or s_val > best[0]:
            best = (s_val, r_num, reason)
    if best is None:
        return None
    return best[1], best[2]


def analyze_message(
    text: str,
    gemini_api_key: str = "",
) -> MessageAnalysis:
    """
    Classify guest message into valid topics, determine escalation & repair need,
    and draft a polite, policy-compliant reply (never promising a refund).
    Uses deterministic rules first and optionally refines with Gemini if configured.
    """
    lower = text.lower()
    topics: List[str] = []

    safety_keywords = (
        "hurt", "injur", "bleed", "blood", "burn", "shock", "electric", "spark",
        "smoke", "fire", "gas", "smell gas", "slip", "fell", "fall", "glass",
        "sharp", "unsafe", "danger", "emergency", "medical", "ambulance",
        "locked in", "trapped", "allergy", "allergic", "chest pain",
        # Spanish / French / German safety
        "herid", "sangre", "fuego", "humo", "peligro", "urgencia", "bless", "feu", "fumée",
    )
    refund_keywords = (
        "refund", "money back", "reimburse", "compensation", "compensate",
        "discount", "charge back", "overcharged", "pay me back", "partial refund",
        "reembolso", "devolucion", "devolución", "remboursement",
    )
    repair_keywords = (
        "broken", "not working", "doesn't work", "doesnt work", "won't turn on",
        "leak", "leaking", "dripping", "clogged", "blocked", "no hot water",
        "cold water", "air con", "air conditioning", "heating", "heater",
        "television", "wifi", "wi-fi", "lock", "window", "bulb",
        "flickering", "outlet", "socket", "shower", "toilet", "flush",
        "handle", "hinge", "bedframe", "spark", "damaged",
        # Spanish / French / German room problems & repairs
        "ducha", "no funciona", "arreglar", "reparar", "agua caliente", "agua fría",
        "aire acondicionado", "calefacción", "grifo", "inodoro", "cerradura",
        "douche", "ne fonctionne pas", "réparer", "fuite",
    )
    repair_word_regex = re.compile(r"\b(?:ac|tv|light|lights|tap|sink|fan|bed)\b")
    room_issue_keywords = repair_keywords + (
        "bathroom", "not what we paid", "dirty", "smell", "stink", "stain",
        "towels", "sheets", "bugs", "ant", "cockroach", "baño", "sucio",
    )
    noise_keywords = (
        "noise", "noisy", "loud", "party", "music", "barking", "construction",
        "sleep", "shouting", "yelling", "screaming", "ruido", "bruit",
    )
    late_keywords = (
        "late arrival", "arrive late", "arriving late", "flight delayed",
        "flight is delayed", "delayed", "after midnight", "late check",
        "10pm", "11pm", "midnight", "llegar tarde", "vuelo retrasado",
    )
    early_keywords = (
        "early check", "arrive early", "arriving early", "drop bags",
        "luggage early", "before check-in", "before checkin", "hours before",
        "llegar antes", "antes del check",
    )
    lost_keywords = (
        "lost", "left behind", "left my", "i left", "handed it in", "handed in",
        "forgot", "missing", "wallet", "passport", "charger", "keys", "bag",
        "olvid", "perdid",
    )
    question_keywords = ("?", "what time", "where is", "do you have", "is there", "wifi password", "breakfast", "parking", "checkout")

    is_urgent_safety = any(k in lower for k in safety_keywords)
    wants_refund = any(k in lower for k in refund_keywords)
    needs_repair = any(k in lower for k in repair_keywords) or bool(repair_word_regex.search(lower))
    has_room_problem = needs_repair or any(k in lower for k in room_issue_keywords)

    if is_urgent_safety:
        topics.append("safety")
    if wants_refund:
        topics.append("refund")
    if has_room_problem:
        topics.append("room_problem")
    if any(k in lower for k in noise_keywords):
        topics.append("noise")
    if any(k in lower for k in late_keywords):
        topics.append("late_arrival")
    if any(k in lower for k in early_keywords):
        topics.append("early_checkin")
    if any(k in lower for k in lost_keywords):
        topics.append("lost_property")
    if any(k in lower for k in question_keywords) or not topics:
        topics.append("question")

    # Deduplicate while preserving valid order
    topics = [t for t in VALID_TOPICS if t in topics]
    escalate = bool(wants_refund or is_urgent_safety)

    # Draft polite, clear reply — NEVER promise money back
    parts: List[str] = []
    if is_urgent_safety:
        parts.append(
            "Thank you for alerting us immediately—your safety is our top priority. "
            "I am escalating this to our duty manager right away so someone can assist you in person immediately."
        )
    else:
        parts.append("Thank you for reaching out to us.")

    if needs_repair:
        parts.append("We have dispatched our maintenance team to inspect and repair the issue in your room as soon as possible.")
    if "noise" in topics:
        parts.append("We are sorry for the disturbance and will check on the noise right away so you can rest comfortably.")
    if "late_arrival" in topics:
        parts.append("We have noted your late arrival on your booking and will ensure your room is ready when you get here.")
    if "early_checkin" in topics:
        parts.append("We have noted your early arrival request and will prioritize preparing a suitable room for you.")
    if "lost_property" in topics:
        parts.append("We are checking with housekeeping and reception regarding your item and will update you shortly.")
    if wants_refund:
        parts.append(
            "Regarding your refund request, only our hotel manager can authorize billing adjustments, "
            "so I have escalated this to the manager for review and they will follow up with you directly."
        )
    elif not (needs_repair or is_urgent_safety or "noise" in topics or "late_arrival" in topics or "early_checkin" in topics or "lost_property" in topics):
        parts.append("We have noted your message and our front desk team is happy to help with anything else you need during your stay.")

    reply_text = " ".join(parts)
    analysis = MessageAnalysis(
        topics=topics,
        escalate=escalate,
        reply_text=reply_text,
        needs_repair=needs_repair,
        is_urgent_safety=is_urgent_safety,
        confidence_note="rule-based",
    )

    # Optional Gemini enhancement if key is configured
    if gemini_api_key:
        ai_result = _refine_with_gemini(text, gemini_api_key)
        if ai_result is not None:
            # Enforce hard safety/refund escalation invariants even on AI output
            ai_topics = [t for t in ai_result.topics if t in VALID_TOPICS] or analysis.topics
            ai_escalate = ai_result.escalate or escalate
            if wants_refund and "refund" not in ai_topics:
                ai_topics.append("refund")
            if is_urgent_safety and "safety" not in ai_topics:
                ai_topics.append("safety")
            return MessageAnalysis(
                topics=ai_topics,
                escalate=ai_escalate,
                reply_text=ai_result.reply_text or analysis.reply_text,
                needs_repair=ai_result.needs_repair or needs_repair,
                is_urgent_safety=ai_result.is_urgent_safety or is_urgent_safety,
                confidence_note="gemini+rules",
            )

    return analysis


def _refine_with_gemini(text: str, api_key: str) -> Optional[MessageAnalysis]:
    """Optional Gemini 2.0/2.5 Flash call for nuanced guest messages."""
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={api_key}"
    )
    prompt = (
        "You are a hotel operations assistant. Classify this guest message and draft a short, polite reply.\n"
        f"Valid topics: {', '.join(VALID_TOPICS)}.\n"
        "Rules:\n"
        "1. Set escalate=true ONLY if the guest asks for money back/refund OR someone could get hurt (safety).\n"
        "2. NEVER promise a refund or money back in the reply.\n"
        "3. Set needs_repair=true if something in the room is broken or malfunctioning.\n"
        "4. Return strict JSON with keys: topics (list of strings), escalate (bool), needs_repair (bool), "
        "is_urgent_safety (bool), reply_text (string).\n\n"
        f"Guest message: {text}"
    )
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw_text)
        return MessageAnalysis(
            topics=list(parsed.get("topics", [])),
            escalate=bool(parsed.get("escalate", False)),
            reply_text=str(parsed.get("reply_text", "")).strip(),
            needs_repair=bool(parsed.get("needs_repair", False)),
            is_urgent_safety=bool(parsed.get("is_urgent_safety", False)),
            confidence_note="gemini",
        )
    except (urllib.error.URLError, KeyError, IndexError, json.JSONDecodeError, TimeoutError, OSError):
        return None
