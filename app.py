import json
import os
import sys
import threading
import uuid
from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.http import FileResponse, HttpResponseBadRequest, JsonResponse
from django.urls import path

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")

BANK = [
    {"word": "FERIAS", "hint": "O que começa hoje à tarde"},
    {"word": "CAFEZINHO", "hint": "Combustível oficial da firma"},
    {"word": "REUNIAO", "hint": "Poderia ter sido um e-mail"},
    {"word": "MALAS", "hint": "Hora de arrumar para viajar"},
    {"word": "PLANILHA", "hint": "Excel chorando em silêncio"},
]

MAX_WRONG = 6
LOCK = threading.Lock()

STATE = {
    "round_idx": 0,
    "secret_word": BANK[0]["word"],
    "hint": BANK[0]["hint"],
    "guessed": set(),
    "wrong_count": 0,
    "status": "playing",
    "last_event": "Rodada iniciada! Chutem uma letra.",
    "players": {},
}

if not settings.configured:
    settings.configure(
        DEBUG=True,
        SECRET_KEY="dev-ultimo-antes-ferias",
        ROOT_URLCONF=__name__,
        ALLOWED_HOSTS=["*"],
        MIDDLEWARE=[],
    )


def normalize_word(text: str) -> str:
    replacements = str.maketrans(
        "ÁÀÃÂÄÉÈÊËÍÌÎÏÓÒÕÔÖÚÙÛÜÇáàãâäéèêëíìîïóòõôöúùûüç",
        "AAAAAEEEEIIIIOOOOOUUUUCAAAAAEEEEIIIIOOOOOUUUUC",
    )
    cleaned = (text or "").translate(replacements).upper()
    return "".join(ch for ch in cleaned if "A" <= ch <= "Z")


def snapshot():
    secret = STATE["secret_word"]
    guessed = STATE["guessed"]
    slots = [ch if ch in guessed else "" for ch in secret]
    board = sorted(STATE["players"].values(), key=lambda p: (-p["score"], p["name"]))
    return {
        "slots": slots,
        "length": len(secret),
        "hint": STATE["hint"],
        "guessed": sorted(guessed),
        "wrongCount": STATE["wrong_count"],
        "maxWrong": MAX_WRONG,
        "status": STATE["status"],
        "revealWord": secret if STATE["status"] != "playing" else None,
        "lastEvent": STATE["last_event"],
        "leaderboard": board,
    }


def parse_body(request):
    if not request.body:
        return {}
    return json.loads(request.body.decode("utf-8"))


def index_view(request):
    response = FileResponse(open(os.path.join(PUBLIC_DIR, "index.html"), "rb"), content_type="text/html; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response


def state_view(request):
    with LOCK:
        return JsonResponse(snapshot())


def join_view(request):
    if request.method != "POST":
        return HttpResponseBadRequest("POST")
    with LOCK:
        token = uuid.uuid4().hex[:8]
        name = f"Jogador-{token[:4].upper()}"
        STATE["players"][token] = {"id": token, "name": name, "score": 0}
        return JsonResponse({"id": token, "name": name, "state": snapshot()})


def leave_view(request):
    if request.method != "POST":
        return HttpResponseBadRequest("POST")
    data = parse_body(request)
    token = str(data.get("id") or "")
    with LOCK:
        if token in STATE["players"]:
            leaving = STATE["players"].pop(token)
            STATE["last_event"] = f'{leaving["name"]} saiu da sala.'
        new_token = uuid.uuid4().hex[:8]
        new_name = f"Jogador-{new_token[:4].upper()}"
        STATE["players"][new_token] = {"id": new_token, "name": new_name, "score": 0}
        return JsonResponse({"id": new_token, "name": new_name, "state": snapshot()})


def name_view(request):
    if request.method != "POST":
        return HttpResponseBadRequest("POST")
    data = parse_body(request)
    token = str(data.get("id") or "")
    with LOCK:
        player = STATE["players"].get(token)
        if player:
            clean = " ".join(str(data.get("name") or "").strip().split())[:18]
            if len(clean) >= 2:
                player["name"] = clean
                STATE["last_event"] = f"{clean} entrou no placar."
        return JsonResponse(snapshot())


def guess_view(request):
    if request.method != "POST":
        return HttpResponseBadRequest("POST")
    data = parse_body(request)
    token = str(data.get("id") or "")
    letter = normalize_word(str(data.get("letter") or ""))[:1]
    with LOCK:
        player = STATE["players"].get(token)
        if player and STATE["status"] == "playing" and letter and letter not in STATE["guessed"]:
            STATE["guessed"].add(letter)
            secret = STATE["secret_word"]
            if letter in secret:
                hits = secret.count(letter)
                player["score"] += hits * 10
                if all(ch in STATE["guessed"] for ch in secret):
                    STATE["status"] = "won"
                    player["score"] += 25
                    STATE["last_event"] = f'{player["name"]} fechou "{secret}" (+25 bônus)!'
                else:
                    STATE["last_event"] = f'{player["name"]} acertou "{letter}" (+{hits * 10} pts).'
            else:
                STATE["wrong_count"] += 1
                player["score"] = max(0, player["score"] - 5)
                if STATE["wrong_count"] >= MAX_WRONG:
                    STATE["status"] = "lost"
                    STATE["last_event"] = f'Fim de jogo! Era "{secret}".'
                else:
                    STATE["last_event"] = f'{player["name"]} errou "{letter}" ({STATE["wrong_count"]}/{MAX_WRONG}).'
        return JsonResponse(snapshot())


def new_round_view(request):
    if request.method != "POST":
        return HttpResponseBadRequest("POST")
    data = parse_body(request)
    token = str(data.get("id") or "")
    custom_word = normalize_word(str(data.get("word") or ""))
    custom_hint = str(data.get("hint") or "").strip()[:80]
    with LOCK:
        player = STATE["players"].get(token)
        if len(custom_word) >= 3:
            STATE["secret_word"] = custom_word
            STATE["hint"] = custom_hint or "Palavra personalizada"
            who = player["name"] if player else "Alguém"
            STATE["last_event"] = f"{who} definiu uma nova palavra!"
        else:
            STATE["round_idx"] = (STATE["round_idx"] + 1) % len(BANK)
            entry = BANK[STATE["round_idx"]]
            STATE["secret_word"] = entry["word"]
            STATE["hint"] = entry["hint"]
            STATE["last_event"] = f'Nova rodada! Dica: {entry["hint"]}'
        STATE["guessed"] = set()
        STATE["wrong_count"] = 0
        STATE["status"] = "playing"
        return JsonResponse(snapshot())


def reset_scores_view(request):
    if request.method != "POST":
        return HttpResponseBadRequest("POST")
    with LOCK:
        for p in STATE["players"].values():
            p["score"] = 0
        STATE["last_event"] = "Placar zerado para a próxima partida."
        return JsonResponse(snapshot())


urlpatterns = [
    path("", index_view),
    path("api/state", state_view),
    path("api/join", join_view),
    path("api/leave", leave_view),
    path("api/name", name_view),
    path("api/guess", guess_view),
    path("api/new-round", new_round_view),
    path("api/reset-scores", reset_scores_view),
]

application = get_wsgi_application()

if __name__ == "__main__":
    from django.core.management import execute_from_command_line

    addr = sys.argv[1] if len(sys.argv) > 1 else "0.0.0.0:3000"
    execute_from_command_line(["manage.py", "runserver", addr, "--noreload"])