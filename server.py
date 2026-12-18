import json
import os
import threading
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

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
    "status": "lobby",  # lobby | playing | won | lost
    "last_event": "Aguardando todos marcarem Pronto para começar a rodada.",
    "players": {},    # token -> {"id": token, "name": str, "score": int, "ready": bool}
    "turn_order": [], # lista de tokens na ordem de entrada
    "host_id": None,  # token de quem tem a vez de escolher a próxima palavra
}


def normalize_word(text: str) -> str:
    replacements = str.maketrans(
        "ÁÀÃÂÄÉÈÊËÍÌÎÏÓÒÕÔÖÚÙÛÜÇáàãâäéèêëíìîïóòõôöúùûüç",
        "AAAAAEEEEIIIIOOOOOUUUUCAAAAAEEEEIIIIOOOOOUUUUC",
    )
    cleaned = (text or "").translate(replacements).upper()
    return "".join(ch for ch in cleaned if "A" <= ch <= "Z")


def sync_host_locked():
    order = [tid for tid in STATE["turn_order"] if tid in STATE["players"]]
    STATE["turn_order"] = order
    if not order:
        STATE["host_id"] = None
        return
    if STATE["host_id"] not in STATE["players"]:
        STATE["host_id"] = order[0]


def advance_host_locked():
    sync_host_locked()
    order = STATE["turn_order"]
    if not order:
        STATE["host_id"] = None
        return
    if STATE["host_id"] in order:
        idx = order.index(STATE["host_id"])
        STATE["host_id"] = order[(idx + 1) % len(order)]
    else:
        STATE["host_id"] = order[0]


def reset_ready_locked(value: bool = False):
    for p in STATE["players"].values():
        p["ready"] = value


def check_all_ready_locked():
    players = list(STATE["players"].values())
    if not players:
        return
    ready_count = sum(1 for p in players if p.get("ready"))
    if STATE["status"] == "lobby" and ready_count == len(players):
        STATE["status"] = "playing"
        STATE["last_event"] = f'Todos prontos! Rodada iniciada — Dica: {STATE["hint"]}'


def snapshot():
    sync_host_locked()
    secret = STATE["secret_word"]
    guessed = STATE["guessed"]
    slots = [ch if ch in guessed else "" for ch in secret]
    board = sorted(STATE["players"].values(), key=lambda p: (-p["score"], p["name"]))
    host_id = STATE["host_id"]
    host_name = STATE["players"][host_id]["name"] if host_id in STATE["players"] else None
    queue_names = [
        STATE["players"][tid]["name"]
        for tid in STATE["turn_order"]
        if tid in STATE["players"]
    ]
    ready_count = sum(1 for p in STATE["players"].values() if p.get("ready"))
    total_players = len(STATE["players"])
    return {
        "slots": slots,
        "length": len(secret),
        "hint": STATE["hint"],
        "guessed": sorted(guessed),
        "wrongCount": STATE["wrong_count"],
        "maxWrong": MAX_WRONG,
        "status": STATE["status"],
        "revealWord": secret if STATE["status"] in ("won", "lost") else None,
        "lastEvent": STATE["last_event"],
        "leaderboard": board,
        "hostId": host_id,
        "hostName": host_name,
        "turnOrder": queue_names,
        "readyCount": ready_count,
        "totalPlayers": total_players,
    }


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def _send_json(self, payload, code=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html_file(self, filename):
        file_path = os.path.join(BASE_DIR, filename)
        if not os.path.exists(file_path):
            self._send_json({"error": f"{filename} não encontrado"}, code=404)
            return
        with open(file_path, "rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/state":
            with LOCK:
                self._send_json(snapshot())
            return
        if path in ("/", "/index.html"):
            self._send_html_file("index.html")
            return
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        data = self._read_json()

        with LOCK:
            if path == "/api/join":
                token = uuid.uuid4().hex[:8]
                name = f"Jogador-{token[:4].upper()}"
                STATE["players"][token] = {"id": token, "name": name, "score": 0, "ready": False}
                STATE["turn_order"].append(token)
                sync_host_locked()
                if STATE["status"] == "playing" and len(STATE["players"]) > 1:
                    # Novo jogador entrou no lobby de espera apenas se ainda não houve chutes
                    pass
                self._send_json({"id": token, "name": name, "state": snapshot()})
                return

            token = str(data.get("id") or "")
            player = STATE["players"].get(token)

            if path == "/api/name" and player:
                clean = " ".join(str(data.get("name") or "").strip().split())[:18]
                if len(clean) >= 2:
                    player["name"] = clean
                    STATE["last_event"] = f"{clean} entrou no placar."
                self._send_json(snapshot())
                return

            if path == "/api/ready" and player:
                current = bool(player.get("ready"))
                player["ready"] = not current
                STATE["last_event"] = (
                    f'{player["name"]} marcou PRONTO.'
                    if player["ready"]
                    else f'{player["name"]} desmarcou pronto.'
                )
                check_all_ready_locked()
                self._send_json(snapshot())
                return

            if path == "/api/leave":
                was_host = token == STATE["host_id"]
                if token and token in STATE["players"]:
                    leaving = STATE["players"].pop(token)
                    STATE["turn_order"] = [t for t in STATE["turn_order"] if t != token]
                    STATE["last_event"] = f'{leaving["name"]} saiu da sala.'
                new_token = uuid.uuid4().hex[:8]
                new_name = f"Jogador-{new_token[:4].upper()}"
                STATE["players"][new_token] = {"id": new_token, "name": new_name, "score": 0, "ready": False}
                STATE["turn_order"].append(new_token)
                if was_host:
                    STATE["host_id"] = new_token
                sync_host_locked()
                check_all_ready_locked()
                self._send_json({"id": new_token, "name": new_name, "state": snapshot()})
                return

            if path == "/api/guess" and player:
                if STATE["status"] != "playing":
                    STATE["last_event"] = "Aguardando todos marcarem Pronto para chutar."
                    self._send_json(snapshot())
                    return
                letter = normalize_word(str(data.get("letter") or ""))[:1]
                if letter and letter not in STATE["guessed"]:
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
                self._send_json(snapshot())
                return

            if path == "/api/skip-turn":
                sync_host_locked()
                if STATE["turn_order"]:
                    skipped = STATE["players"].get(STATE["host_id"], {}).get("name", "Alguém")
                    advance_host_locked()
                    next_name = STATE["players"].get(STATE["host_id"], {}).get("name", "Ninguém")
                    STATE["last_event"] = f"{skipped} pulou a vez. Agora é a vez de {next_name} escolher a palavra."
                self._send_json(snapshot())
                return

            if path == "/api/new-round":
                sync_host_locked()
                current_host = STATE["host_id"]
                if current_host and token != current_host:
                    host_name = STATE["players"][current_host]["name"]
                    self._send_json({
                        **snapshot(),
                        "lastEvent": f"Apenas {host_name} pode iniciar a próxima rodada agora (ou use Pular vez)."
                    })
                    return

                custom_word = normalize_word(str(data.get("word") or ""))
                custom_hint = str(data.get("hint") or "").strip()[:80]
                chooser_name = player["name"] if player else "Alguém"

                if len(custom_word) >= 3:
                    STATE["secret_word"] = custom_word
                    STATE["hint"] = custom_hint or "Palavra personalizada"
                    STATE["last_event"] = f"{chooser_name} preparou uma nova palavra! Marquem Pronto."
                else:
                    STATE["round_idx"] = (STATE["round_idx"] + 1) % len(BANK)
                    entry = BANK[STATE["round_idx"]]
                    STATE["secret_word"] = entry["word"]
                    STATE["hint"] = entry["hint"]
                    STATE["last_event"] = f'Nova rodada (banco) por {chooser_name}! Dica: {entry["hint"]} — Marquem Pronto.'

                STATE["guessed"] = set()
                STATE["wrong_count"] = 0
                STATE["status"] = "lobby"
                reset_ready_locked(False)
                advance_host_locked()
                self._send_json(snapshot())
                return

            if path == "/api/reset-scores":
                for p in STATE["players"].values():
                    p["score"] = 0
                STATE["last_event"] = "Placar zerado para a próxima partida."
                self._send_json(snapshot())
                return

            self._send_json({"error": "rota inválida"}, code=404)


if __name__ == "__main__":
    host = "0.0.0.0"
    port = int(os.environ.get("PORT", "3000"))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Forca Python rodando em http://{host}:{port}")
    server.serve_forever()