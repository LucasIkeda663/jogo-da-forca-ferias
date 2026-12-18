import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Body, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from upstash_redis import Redis

APP_DIR = Path(__file__).resolve().parent
STATE_KEY = "ultimo-antes-ferias:state:v1"
LOCK_KEY = "ultimo-antes-ferias:lock:v1"
LOCK_RELEASE_SCRIPT = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"

BANK = [
    {"word": "FERIAS", "hint": "O que começa hoje à tarde"},
    {"word": "CAFEZINHO", "hint": "Combustível oficial da firma"},
    {"word": "REUNIAO", "hint": "Poderia ter sido um e-mail"},
    {"word": "MALAS", "hint": "Hora de arrumar para viajar"},
    {"word": "PLANILHA", "hint": "Excel chorando em silêncio"},
]
MAX_WRONG = 6
INACTIVITY_SECONDS = 300  # 5 minutos sem atividade

app = FastAPI(title="Jogo da Forca - Último dia antes das férias")


def get_redis() -> Redis:
    url = os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL")
    token = os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")
    if not url or not token:
        raise HTTPException(
            status_code=503,
            detail="Banco não configurado. Conecte o Upstash Redis ao projeto Vercel e faça um novo deploy.",
        )
    return Redis(url=url, token=token, rest_retries=1, allow_telemetry=False)


def initial_state():
    return {
        "round_idx": 0,
        "secret_word": "",
        "hint": "Aguardando a pessoa da vez escolher a palavra",
        "guessed": [],
        "wrong_count": 0,
        "status": "choosing",
        "last_event": "Aguardando a pessoa da vez escolher a palavra para iniciar a rodada.",
        "players": {},
        "turn_order": [],
        "host_id": None,
    }


def load_state(redis: Redis):
    raw = redis.get(STATE_KEY)
    if not raw:
        return initial_state()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if isinstance(raw, dict):
        return raw
    return json.loads(raw)


def save_state(redis: Redis, state):
    redis.set(STATE_KEY, json.dumps(state, ensure_ascii=False, separators=(",", ":")))


def remove_inactive_players(state):
    now = time.time()
    expired = [
        token for token, player in state["players"].items()
        if now - float(player.get("last_seen", 0)) > INACTIVITY_SECONDS
    ]
    for token in expired:
        player = state["players"].pop(token, None)
        if player:
            state["last_event"] = f"{player.get('name', 'Um jogador')} foi removido por inatividade."
    if expired:
        state["turn_order"] = [token for token in state["turn_order"] if token in state["players"]]
        sync_host(state)


def mutate_state(mutator: Callable):
    redis = get_redis()
    lock_token = uuid.uuid4().hex
    acquired = False
    for _ in range(30):
        if redis.set(LOCK_KEY, lock_token, nx=True, px=30000):
            acquired = True
            break
        time.sleep(0.05)
    if not acquired:
        raise HTTPException(status_code=503, detail="A sala está ocupada. Tente novamente em alguns segundos.")
    try:
        state = load_state(redis)
        remove_inactive_players(state)
        result = mutator(state)
        save_state(redis, state)
        return result
    finally:
        try:
            redis.execute(["EVAL", LOCK_RELEASE_SCRIPT, "1", LOCK_KEY, lock_token])
        except Exception:
            # O bloqueio também expira automaticamente em 30 segundos.
            pass


def normalize_word(text: str) -> str:
    replacements = str.maketrans(
        "ÁÀÃÂÄÉÈÊËÍÌÎÏÓÒÕÔÖÚÙÛÜÇáàãâäéèêëíìîïóòõôöúùûüç",
        "AAAAAEEEEIIIIOOOOOUUUUCAAAAAEEEEIIIIOOOOOUUUUC",
    )
    cleaned = (text or "").translate(replacements).upper()
    return "".join(ch for ch in cleaned if "A" <= ch <= "Z")


def sync_host(state):
    order = [tid for tid in state["turn_order"] if tid in state["players"]]
    state["turn_order"] = order
    if not order:
        state["host_id"] = None
    elif state["host_id"] not in state["players"]:
        state["host_id"] = order[0]


def advance_host(state):
    sync_host(state)
    order = state["turn_order"]
    if not order:
        state["host_id"] = None
    elif state["host_id"] in order:
        idx = order.index(state["host_id"])
        state["host_id"] = order[(idx + 1) % len(order)]
    else:
        state["host_id"] = order[0]


def reset_ready(state, value=False):
    for player in state["players"].values():
        player["ready"] = value


def check_all_ready(state):
    players = list(state["players"].values())
    if not players:
        return
    ready_count = sum(1 for player in players if player.get("ready"))
    if state["status"] == "lobby" and ready_count == len(players):
        state["status"] = "playing"
        state["last_event"] = f"Todos prontos! Rodada iniciada — Dica: {state['hint']}"


def public_player_id(token, player):
    return player.get("public_id") or hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def snapshot(state):
    sync_host(state)
    secret = state["secret_word"]
    guessed = set(state["guessed"])
    slots = [ch if ch in guessed else "" for ch in secret]
    revealed_count = sum(1 for ch in slots if ch)
    min_revealed_for_word = (len(secret) + 2) // 3
    word_guess_bonus = max(10, 50 - max(0, revealed_count - min_revealed_for_word) * 5)
    board = [{"id": public_player_id(token, p), "name": p.get("name", "Jogador"),
              "score": int(p.get("score", 0)), "ready": bool(p.get("ready", False))}
             for token, p in state["players"].items()]
    board.sort(key=lambda p: (-p["score"], p["name"].casefold()))
    host_token = state["host_id"]
    host_id = public_player_id(host_token, state["players"][host_token]) if host_token in state["players"] else None
    host_name = state["players"][host_token]["name"] if host_token in state["players"] else None
    queue_names = [state["players"][tid]["name"] for tid in state["turn_order"] if tid in state["players"]]
    ready_count = sum(1 for player in state["players"].values() if player.get("ready"))
    return {
        "slots": slots,
        "length": len(secret),
        "revealedCount": revealed_count,
        "minRevealedForWord": min_revealed_for_word,
        "wordGuessBonus": word_guess_bonus,
        "hint": state["hint"],
        "guessed": sorted(guessed),
        "wrongCount": state["wrong_count"],
        "maxWrong": MAX_WRONG,
        "status": state["status"],
        "revealWord": secret if state["status"] in ("won", "lost") else None,
        "lastEvent": state["last_event"],
        "leaderboard": board,
        "hostId": host_id,
        "hostName": host_name,
        "turnOrder": queue_names,
        "readyCount": ready_count,
        "totalPlayers": len(state["players"]),
    }


@app.get("/")
def home():
    return FileResponse(APP_DIR / "index.html", media_type="text/html")


@app.get("/api/state")
def api_state():
    redis = get_redis()
    state = load_state(redis)
    remove_inactive_players(state)
    return JSONResponse(snapshot(state), headers={"Cache-Control": "no-store"})


@app.post("/api/heartbeat")
def api_heartbeat(data: dict = Body(default={})):
    def action(state):
        token = str(data.get("id") or "")
        player = state["players"].get(token)
        if not player:
            return {"expired": True, "state": snapshot(state)}
        player["last_seen"] = time.time()
        return {"expired": False, "state": snapshot(state)}
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/join")
def api_join(data: dict = Body(default={})):
    def action(state):
        # Só cria uma sessão quando a pessoa informa um apelido válido.
        session_key = str(data.get("session_key") or "").strip()[:100]
        name = " ".join(str(data.get("name") or "").strip().split())[:18]
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="Digite um apelido com pelo menos 2 caracteres para entrar.")
        if session_key:
            for existing_id, existing in state["players"].items():
                if existing.get("session_key") == session_key:
                    existing["last_seen"] = time.time()
                    existing["name"] = name
                    return {"id": existing_id, "publicId": public_player_id(existing_id, existing), "name": name, "state": snapshot(state)}
        token = uuid.uuid4().hex[:8]
        state["players"][token] = {
            "id": token, "public_id": uuid.uuid4().hex[:12], "name": name,
            "score": 0, "ready": False, "last_seen": time.time(), "session_key": session_key,
        }
        state["turn_order"].append(token)
        sync_host(state)
        return {"id": token, "publicId": public_player_id(token, state["players"][token]), "name": name, "state": snapshot(state)}
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/name")
def api_name(data: dict = Body(default={} )):
    def action(state):
        token = str(data.get("id") or "")
        player = state["players"].get(token)
        if player:
            clean = " ".join(str(data.get("name") or "").strip().split())[:18]
            if len(clean) >= 2:
                player["name"] = clean
                state["last_event"] = f"{clean} entrou no placar."
        return snapshot(state)
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/ready")
def api_ready(data: dict = Body(default={} )):
    def action(state):
        token = str(data.get("id") or "")
        player = state["players"].get(token)
        if player and state["status"] == "lobby":
            player["ready"] = not bool(player.get("ready"))
            state["last_event"] = (
                f"{player['name']} marcou PRONTO." if player["ready"]
                else f"{player['name']} desmarcou pronto."
            )
            check_all_ready(state)
        return snapshot(state)
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/leave")
def api_leave(data: dict = Body(default={} )):
    def action(state):
        token = str(data.get("id") or "")
        if token and token in state["players"]:
            leaving = state["players"].pop(token)
            state["turn_order"] = [item for item in state["turn_order"] if item != token]
            state["last_event"] = f"{leaving['name']} saiu da sala."
            sync_host(state)
            check_all_ready(state)
        return snapshot(state)
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/guess")
def api_guess(data: dict = Body(default={} )):
    def action(state):
        token = str(data.get("id") or "")
        player = state["players"].get(token)
        if not player:
            return snapshot(state)
        if state["status"] != "playing":
            state["last_event"] = "Aguardando todos marcarem Pronto para chutar."
            return snapshot(state)
        letter = normalize_word(str(data.get("letter") or ""))
        if len(letter) != 1:
            state["last_event"] = "Escolha apenas uma letra por vez."
            return snapshot(state)
        guessed = set(state["guessed"])
        if letter and letter not in guessed:
            guessed.add(letter)
            state["guessed"] = sorted(guessed)
            secret = state["secret_word"]
            if letter in secret:
                hits = secret.count(letter)
                player["score"] += hits * 10
                if all(ch in guessed for ch in secret):
                    state["status"] = "won"
                    player["score"] += 25
                    state["last_event"] = f"{player['name']} fechou \"{secret}\" (+25 bônus)!"
                else:
                    state["last_event"] = f"{player['name']} acertou \"{letter}\" (+{hits * 10} pts)."
            else:
                state["wrong_count"] += 1
                player["score"] = max(0, player["score"] - 5)
                if state["wrong_count"] >= MAX_WRONG:
                    state["status"] = "lost"
                    state["last_event"] = f"Fim de jogo! Era \"{secret}\"."
                else:
                    state["last_event"] = f"{player['name']} errou \"{letter}\" ({state['wrong_count']}/{MAX_WRONG})."
        return snapshot(state)
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/guess-word")
def api_guess_word(data: dict = Body(default={} )):
    def action(state):
        token = str(data.get("id") or "")
        player = state["players"].get(token)
        if not player:
            return snapshot(state)
        if state["status"] != "playing":
            state["last_event"] = "Aguardando todos marcarem Pronto para tentar a palavra."
            return snapshot(state)
        attempt = normalize_word(str(data.get("word") or ""))
        if len(attempt) < 2:
            state["last_event"] = "Digite a palavra completa para tentar."
            return snapshot(state)
        secret = state["secret_word"]
        revealed_count = sum(1 for ch in secret if ch in set(state["guessed"]))
        min_revealed = (len(secret) + 2) // 3
        if revealed_count < min_revealed:
            state["last_event"] = f"Revele pelo menos {min_revealed} letras da palavra antes de tentar adivinhar. ({revealed_count}/{min_revealed})"
            return snapshot(state)
        bonus = max(10, 50 - max(0, revealed_count - min_revealed) * 5)
        if attempt == secret:
            player["score"] += bonus
            state["status"] = "won"
            state["last_event"] = f"{player['name']} acertou a palavra completa (+{bonus} bônus)!"
        else:
            state["wrong_count"] += 1
            player["score"] = max(0, player["score"] - 5)
            if state["wrong_count"] >= MAX_WRONG:
                state["status"] = "lost"
                state["last_event"] = f"Fim de jogo! Era \"{secret}\"."
            else:
                state["last_event"] = f"{player['name']} tentou a palavra e errou ({state['wrong_count']}/{MAX_WRONG})."
        return snapshot(state)
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/skip-turn")
def api_skip_turn(data: dict = Body(default={} )):
    def action(state):
        sync_host(state)
        token = str(data.get("id") or "")
        if not token or token != state.get("host_id"):
            return snapshot(state)
        if state["turn_order"]:
            skipped = state["players"].get(state["host_id"], {}).get("name", "Alguém")
            advance_host(state)
            next_name = state["players"].get(state["host_id"], {}).get("name", "Ninguém")
            state["last_event"] = f"{skipped} pulou a vez. Agora é a vez de {next_name} escolher a palavra."
        return snapshot(state)
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/new-round")
def api_new_round(data: dict = Body(default={} )):
    def action(state):
        sync_host(state)
        token = str(data.get("id") or "")
        current_host = state["host_id"]
        if current_host and token != current_host:
            host_name = state["players"][current_host]["name"]
            result = snapshot(state)
            result["lastEvent"] = f"Apenas {host_name} pode iniciar a próxima rodada agora (ou use Pular vez)."
            return result
        if state["status"] not in ("choosing", "won", "lost"):
            result = snapshot(state)
            result["lastEvent"] = "Aguarde o fim da rodada para escolher a próxima palavra."
            return result
        custom_word = normalize_word(str(data.get("word") or ""))
        custom_hint = str(data.get("hint") or "").strip()[:80]
        chooser_name = state["players"].get(token, {}).get("name", "Alguém")
        if len(custom_word) < 3:
            result = snapshot(state)
            result["lastEvent"] = "Escolha uma palavra com pelo menos 3 letras para iniciar a rodada."
            return result
        state["secret_word"] = custom_word
        state["hint"] = custom_hint or "Palavra escolhida"
        state["last_event"] = f"{chooser_name} escolheu a palavra! Todos podem marcar Pronto."
        state["guessed"] = []
        state["wrong_count"] = 0
        state["status"] = "lobby"
        reset_ready(state, False)
        advance_host(state)
        return snapshot(state)
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})


@app.post("/api/reset-scores")
def api_reset_scores(data: dict = Body(default={} )):
    def action(state):
        token = str(data.get("id") or "")
        if not token or token != state.get("host_id"):
            return snapshot(state)
        for player in state["players"].values():
            player["score"] = 0
        state["last_event"] = "Placar zerado para a próxima partida."
        return snapshot(state)
    return JSONResponse(mutate_state(action), headers={"Cache-Control": "no-store"})
