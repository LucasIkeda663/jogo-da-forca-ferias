import asyncio
import hashlib
import json
import os
import random
import time
import uuid
from pathlib import Path
from typing import Callable

import httpx
from fastapi import FastAPI, Body, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from upstash_redis import Redis

APP_DIR = Path(__file__).resolve().parent
STATE_KEY = "ultimo-antes-ferias:state:v1"
LOCK_KEY = "ultimo-antes-ferias:lock:v1"
LOCK_RELEASE_SCRIPT = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
EVENT_CHANNEL = "forca-firma:events"

BANK = [
    {"word": "FERIAS", "hint": "Período de descanso tão esperado"},
    {"word": "CAFEZINHO", "hint": "Combustível oficial da firma"},
    {"word": "REUNIAO", "hint": "Poderia ter sido um e-mail"},
    {"word": "MALAS", "hint": "A gente arruma antes de viajar"},
    {"word": "PLANILHA", "hint": "Onde os números vivem"},
    {"word": "ESCRITORIO", "hint": "Lugar onde muita gente trabalha"},
    {"word": "ALMOCO", "hint": "Pausa gostosa no meio do dia"},
    {"word": "DESCANSO", "hint": "O que todo mundo merece"},
    {"word": "VIAGEM", "hint": "Passeio para outro lugar"},
    {"word": "PRAIA", "hint": "Lugar de areia, mar e sol"},
    {"word": "PISCINA", "hint": "Boa opção para se refrescar"},
    {"word": "PROTETOR", "hint": "Não pode faltar no sol"},
    {"word": "CHURRASCO", "hint": "Encontro com comida na brasa"},
    {"word": "FAMILIA", "hint": "Pessoas queridas da nossa vida"},
    {"word": "AMIZADE", "hint": "Relação de carinho e confiança"},
    {"word": "ANIVERSARIO", "hint": "Comemoração de mais um ano de vida"},
    {"word": "PRESENTE", "hint": "Surpresa embrulhada para alguém"},
    {"word": "BOLO", "hint": "Doce comum em comemorações"},
    {"word": "MUSICA", "hint": "Pode animar qualquer ambiente"},
    {"word": "FILME", "hint": "História para assistir na tela"},
    {"word": "SERIE", "hint": "Episódios para maratonar"},
    {"word": "FUTEBOL", "hint": "Esporte de bola muito popular no Brasil"},
    {"word": "CAMPEONATO", "hint": "Disputa para descobrir o melhor"},
    {"word": "VIDEOGAME", "hint": "Diversão com controle e tela"},
    {"word": "CELULAR", "hint": "Aparelho que quase ninguém larga"},
    {"word": "INTERNET", "hint": "Conecta pessoas do mundo todo"},
    {"word": "COMPUTADOR", "hint": "Ferramenta de trabalho e diversão"},
    {"word": "TECLADO", "hint": "Tem letras, números e algumas teclas especiais"},
    {"word": "MOUSE", "hint": "Ajuda a controlar o computador"},
    {"word": "IMPRESSORA", "hint": "Máquina que coloca o arquivo no papel"},
    {"word": "ENTREGA", "hint": "Quando algo chega ao destino"},
    {"word": "CLIENTE", "hint": "Pessoa que compra ou contrata um serviço"},
    {"word": "EQUIPE", "hint": "Grupo que trabalha junto"},
    {"word": "CHEFE", "hint": "Pessoa que coordena o trabalho"},
    {"word": "SALARIO", "hint": "Pagamento pelo trabalho"},
    {"word": "FERIADO", "hint": "Dia de folga no calendário"},
    {"word": "SEGUNDA", "hint": "Primeiro dia útil para muita gente"},
    {"word": "SEXTAFEIRA", "hint": "Dia que anuncia o fim de semana"},
    {"word": "FIMDESEMANA", "hint": "Sábado e domingo juntos"},
    {"word": "ACADEMIA", "hint": "Lugar para treinar o corpo"},
    {"word": "CAMINHADA", "hint": "Exercício feito colocando um pé na frente do outro"},
    {"word": "BICICLETA", "hint": "Veículo de duas rodas movido a pedal"},
    {"word": "RESTAURANTE", "hint": "Lugar para fazer uma refeição"},
    {"word": "PIPOCA", "hint": "Petisco clássico para ver filme"},
    {"word": "SORVETE", "hint": "Doce gelado muito bom no calor"},
    {"word": "CHOCOLATE", "hint": "Doce feito a partir do cacau"},
    {"word": "HAMBURGUER", "hint": "Lanche com pão e recheio"},
    {"word": "PIZZA", "hint": "Massa redonda que pode ter vários sabores"},
    {"word": "AVENTURA", "hint": "Experiência cheia de emoção"},
    {"word": "SURPRESA", "hint": "Algo inesperado"},
    {"word": "ALEGRIA", "hint": "Sentimento de felicidade"},
    {"word": "DIVERSAO", "hint": "O objetivo de um bom jogo"},
    {"word": "FOTOGRAFIA", "hint": "Registro de um momento"},
    {"word": "RELAXAR", "hint": "Ficar tranquilo e sem preocupação"},
    {"word": "DESPERTADOR", "hint": "Toca para acordar"},
    {"word": "GUARDAROUPA", "hint": "Móvel onde ficam as roupas"},
    {"word": "CHUVEIRO", "hint": "Equipamento para tomar banho"},
    {"word": "TRAVESSEIRO", "hint": "Apoia a cabeça na hora de dormir"},
    {"word": "CHAVE", "hint": "Abre uma porta ou fechadura"},
    {"word": "MOCHILA", "hint": "Bolsa carregada nas costas"},
    {"word": "AEROPORTO", "hint": "Lugar de embarque para voos"},
    {"word": "PASSAPORTE", "hint": "Documento usado em viagens internacionais"},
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
    selected = random.choice(BANK)
    return {
        "round_idx": 1,
        "secret_word": selected["word"],
        "hint": selected["hint"],
        "guessed": [],
        "wrong_count": 0,
        "status": "lobby",
        "last_event": "Nova palavra sorteada automaticamente. Todos podem marcar Pronto.",
        "players": {},
        "turn_order": [],
        "host_id": None,
        "current_turn_id": None,
        "state_version": 0,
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
        # Cada resposta de mutação recebe uma versão monotônica do estado.
        state["state_version"] = int(state.get("state_version", 0)) + 1
        result = mutator(state)
        save_state(redis, state)
        # Publica somente um aviso de atualização; o estado completo continua no Redis.
        # Se o Pub/Sub falhar, a jogada continua válida e o polling serve de contingência.
        try:
            redis.publish(EVENT_CHANNEL, str(state.get("state_version", 0)))
        except Exception:
            pass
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


def sync_turn(state):
    order = [tid for tid in state.get("turn_order", []) if tid in state["players"]]
    state["turn_order"] = order
    eligible = [tid for tid in order if int(state["players"][tid].get("wrong_count", 0)) < MAX_WRONG]
    if state.get("current_turn_id") not in eligible:
        state["current_turn_id"] = eligible[0] if eligible else None


def advance_turn(state):
    order = [tid for tid in state.get("turn_order", []) if tid in state["players"]]
    state["turn_order"] = order
    eligible = [tid for tid in order if int(state["players"][tid].get("wrong_count", 0)) < MAX_WRONG]
    current = state.get("current_turn_id")
    if not eligible:
        state["current_turn_id"] = None
        return
    if current in order:
        start = order.index(current)
        for offset in range(1, len(order) + 1):
            candidate = order[(start + offset) % len(order)]
            if candidate in eligible:
                state["current_turn_id"] = candidate
                return
    state["current_turn_id"] = eligible[0]


def reset_ready(state, value=False):
    for player in state["players"].values():
        player["ready"] = value


def check_all_ready(state):
    players = list(state["players"].values())
    if not players:
        return
    ready_count = sum(1 for player in players if player.get("ready"))
    if ready_count != len(players):
        return

    if state["status"] in ("won", "lost"):
        previous_word = state.get("secret_word", "")
        candidates = [item for item in BANK if item["word"] != previous_word]
        selected = random.choice(candidates or BANK)
        state["secret_word"] = selected["word"]
        state["hint"] = selected["hint"]
        state["round_idx"] = int(state.get("round_idx", 0)) + 1
        state["guessed"] = []
        state["wrong_count"] = 0
        for player in state["players"].values():
            player["wrong_count"] = 0
        state["status"] = "playing"
        state["last_event"] = f"Todos prontos! Nova rodada iniciada automaticamente — Dica: {state['hint']}"
    elif state["status"] == "lobby":
        state["status"] = "playing"
        state["last_event"] = f"Todos prontos! Rodada iniciada — Dica: {state['hint']}"


def public_player_id(token, player):
    return player.get("public_id") or hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def snapshot(state):
    sync_host(state)
    sync_turn(state)
    secret = state["secret_word"]
    guessed = set(state["guessed"])
    slots = [ch if ch in guessed else "" for ch in secret]
    revealed_count = sum(1 for ch in slots if ch)
    min_revealed_for_word = (len(secret) + 2) // 3
    word_guess_bonus = max(10, 50 - max(0, revealed_count - min_revealed_for_word) * 5)
    board = [{
        "id": public_player_id(token, p),
        "name": p.get("name", "Jogador"),
        "score": int(p.get("score", 0)),
        "ready": bool(p.get("ready", False)),
        "wrongCount": int(p.get("wrong_count", 0)),
        "livesRemaining": max(0, MAX_WRONG - int(p.get("wrong_count", 0))),
        "eliminated": int(p.get("wrong_count", 0)) >= MAX_WRONG,
    } for token, p in state["players"].items()]
    board.sort(key=lambda p: (-p["score"], p["name"].casefold()))
    host_token = state["host_id"]
    host_id = public_player_id(host_token, state["players"][host_token]) if host_token in state["players"] else None
    host_name = state["players"][host_token]["name"] if host_token in state["players"] else None
    queue_names = [state["players"][tid]["name"] for tid in state["turn_order"] if tid in state["players"]]
    current_turn_token = state.get("current_turn_id")
    current_turn_id = public_player_id(current_turn_token, state["players"][current_turn_token]) if current_turn_token in state["players"] else None
    current_turn_name = state["players"][current_turn_token]["name"] if current_turn_token in state["players"] else None
    ready_count = sum(1 for player in state["players"].values() if player.get("ready"))
    return {
        "stateVersion": int(state.get("state_version", 0)),
        "slots": slots, "length": len(secret), "revealedCount": revealed_count,
        "minRevealedForWord": min_revealed_for_word, "wordGuessBonus": word_guess_bonus,
        "hint": state["hint"], "guessed": sorted(guessed), "wrongCount": 0,
        "maxWrong": MAX_WRONG, "status": state["status"],
        "revealWord": secret if state["status"] in ("won", "lost") else None,
        "lastEvent": state["last_event"], "leaderboard": board,
        "hostId": host_id, "hostName": host_name, "turnOrder": queue_names,
        "currentTurnId": current_turn_id, "currentTurnName": current_turn_name,
        "readyCount": ready_count, "totalPlayers": len(state["players"]),
    }


@app.websocket("/ws")
async def realtime_websocket(websocket: WebSocket):
    await websocket.accept()

    redis_url = os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL")
    redis_token = os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")
    if not redis_url or not redis_token:
        await websocket.close(code=1011)
        return

    headers = {
        "Authorization": f"Bearer {redis_token}",
        "Accept": "text/event-stream",
    }

    async def forward_events():
        subscribe_url = f"{redis_url.rstrip('/')}/subscribe/{EVENT_CHANNEL}"
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("POST", subscribe_url, headers=headers) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if line.startswith("data: message,"):
                        await websocket.send_text("update")

    async def receive_client_messages():
        while True:
            await websocket.receive_text()

    tasks = {
        asyncio.create_task(forward_events()),
        asyncio.create_task(receive_client_messages()),
    }
    try:
        done, pending = await asyncio.wait(
            tasks, return_when=asyncio.FIRST_COMPLETED
        )
        for task in done:
            task.result()
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await websocket.close()
        except Exception:
            pass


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
            "score": 0, "ready": False, "wrong_count": 0, "last_seen": time.time(), "session_key": session_key,
        }
        state["turn_order"].append(token)
        sync_host(state)
        sync_turn(state)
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
        if player and state["status"] in ("lobby", "won", "lost"):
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
            sync_turn(state)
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
            state["last_event"] = "A rodada não está em andamento."
            return snapshot(state)
        player.setdefault("wrong_count", 0)
        sync_turn(state)
        if token != state.get("current_turn_id"):
            current = state.get("current_turn_id")
            state["last_event"] = "Agora é a vez de " + state["players"][current]["name"] + "." if current else "Não há jogadores aptos nesta rodada."
            return snapshot(state)
        if player["wrong_count"] >= MAX_WRONG:
            advance_turn(state)
            return snapshot(state)
        letter = normalize_word(str(data.get("letter") or ""))
        if len(letter) != 1:
            state["last_event"] = "Escolha apenas uma letra por vez."
            return snapshot(state)
        guessed = set(state["guessed"])
        if letter in guessed:
            state["last_event"] = f"A letra {letter} já foi tentada."
            return snapshot(state)
        guessed.add(letter)
        state["guessed"] = sorted(guessed)
        secret = state["secret_word"]
        if letter in secret:
            hits = secret.count(letter)
            player["score"] += hits * 10
            if all(ch in guessed for ch in secret):
                state["status"] = "won"
                reset_ready(state, False)
                player["score"] += 25
                state["last_event"] = f"{player['name']} fechou a palavra (+{hits * 10 + 25} pts)!"
            else:
                state["last_event"] = f"{player['name']} acertou a letra {letter} (+{hits * 10} pts)."
        else:
            player["wrong_count"] += 1
            player["score"] = max(0, player["score"] - 5)
            lives = MAX_WRONG - player["wrong_count"]
            if lives <= 0:
                state["last_event"] = f"{player['name']} perdeu todas as vidas e foi eliminado desta rodada."
            else:
                state["last_event"] = f"{player['name']} errou {letter} e perdeu uma vida ({lives}/{MAX_WRONG} restantes)."
            active_players = [p for p in state["players"].values() if int(p.get("wrong_count", 0)) < MAX_WRONG]
            if not active_players:
                state["status"] = "lost"
                reset_ready(state, False)
                state["last_event"] = f"Todos foram eliminados! A palavra era {secret}."
        if state["status"] == "playing":
            advance_turn(state)
            current = state.get("current_turn_id")
            if current:
                state["last_event"] += " Próxima vez: " + state["players"][current]["name"] + "."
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
            state["last_event"] = "A rodada não está em andamento."
            return snapshot(state)
        player.setdefault("wrong_count", 0)
        sync_turn(state)
        if token != state.get("current_turn_id"):
            current = state.get("current_turn_id")
            state["last_event"] = "Agora é a vez de " + state["players"][current]["name"] + "." if current else "Não há jogadores aptos nesta rodada."
            return snapshot(state)
        if player["wrong_count"] >= MAX_WRONG:
            advance_turn(state)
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
            reset_ready(state, False)
            state["last_event"] = f"{player['name']} acertou a palavra completa (+{bonus} bônus)!"
        else:
            player["wrong_count"] += 1
            player["score"] = max(0, player["score"] - 5)
            lives = MAX_WRONG - player["wrong_count"]
            if lives <= 0:
                state["last_event"] = f"{player['name']} errou a palavra e foi eliminado desta rodada."
            else:
                state["last_event"] = f"{player['name']} errou a palavra e perdeu uma vida ({lives}/{MAX_WRONG} restantes)."
            active_players = [p for p in state["players"].values() if int(p.get("wrong_count", 0)) < MAX_WRONG]
            if not active_players:
                state["status"] = "lost"
                reset_ready(state, False)
                state["last_event"] = f"Todos foram eliminados! A palavra era {secret}."
        if state["status"] == "playing":
            advance_turn(state)
            current = state.get("current_turn_id")
            if current:
                state["last_event"] += " Próxima vez: " + state["players"][current]["name"] + "."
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
            state["last_event"] = f"{skipped} pulou a vez. Agora é a vez de {next_name} sortear a palavra."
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
