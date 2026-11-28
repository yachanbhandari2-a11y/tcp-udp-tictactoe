"""
TCP + UDP Tic-Tac-Toe Duel
Computer Networks - Week 11 (Transport Layer: TCP and UDP)

Two players, one game, TWO transport protocols at the same time:

  TCP  -> the game moves (MOVE 4, RESET).
          A lost or reordered move would break the game, so we need TCP:
          connection-oriented, reliable, in-order delivery.

  UDP  -> the live mouse cursor and the quick reactions (GG!, Nice!, ...).
          They are fast and "nice to have". If one is lost, nobody cares,
          so UDP's no-handshake / no-retransmission style is perfect.

How to run (two terminals on the same laptop):

  Terminal 1:  python tictactoe.py host
  Terminal 2:  python tictactoe.py join

(If you run it with no arguments, a small start screen lets you choose.)
To play from two laptops on the same Wi-Fi:  python tictactoe.py join <host-ip>

The slider "Simulated UDP packet loss" throws away incoming UDP packets on
purpose, so you can SEE that UDP never resends anything. TCP is not affected,
because the operating system's TCP retransmits lost segments by itself.

Network monitor (right side of the window):
  - A TCP "ping" every second gives the round-trip time (RTT). "avg" and
    "timeout" use the formulas TCP uses for its retransmission timer:
        EstimatedRTT = 0.875 * EstimatedRTT + 0.125 * SampleRTT
        DevRTT       = 0.75  * DevRTT       + 0.25  * |SampleRTT - EstimatedRTT|
        Timeout      = EstimatedRTT + 4 * DevRTT
  - A UDP "probe" 10 times per second. Every probe carries a sequence number
    (like TCP's), so the receiver can see which probes are missing (packet
    loss) and how much the arrival times wobble (jitter).
  Move the packet loss slider and watch the UDP loss graph react.
"""

import collections
import queue
import random
import socket
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox

# ----------------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------------
TCP_PORT = 50500        # the host listens here (TCP)
UDP_PORT_HOST = 50501   # the host's UDP socket
UDP_PORT_JOIN = 50502   # the joiner's UDP socket (different port because both
                        # programs run on the same laptop)

CELL = 100              # size of one board cell in pixels
BOARD = CELL * 3
WIN_LINES = [(0, 1, 2), (3, 4, 5), (6, 7, 8),
             (0, 3, 6), (1, 4, 7), (2, 5, 8),
             (0, 4, 8), (2, 4, 6)]
REACTIONS = ["GG!", "Nice!", "Oops", "Wow!"]
GRAPH_W = 322           # size of the small live graphs (pixels)
GRAPH_H = 60
PROBE_INTERVAL = 0.1    # one UDP probe every 0.1 s (10 per second)

COLORS = {"X": "#1c71d8", "O": "#e01b24"}
TCP_COLOR = "#1a5fb4"
UDP_COLOR = "#26a269"


# ----------------------------------------------------------------------------
# Part 1: the game rules (no networking, no GUI)
# ----------------------------------------------------------------------------
class TicTacToe:
    def __init__(self):
        self.reset()

    def reset(self):
        self.board = [""] * 9
        self.turn = "X"          # X always starts (X = host)
        self.over = False
        self.winner = None       # "X", "O" or None (None + over = draw)
        self.win_cells = ()

    def play(self, i, mark):
        """Try to place `mark` in cell i. Returns True if the move was legal."""
        if self.over or mark != self.turn or not (0 <= i < 9) or self.board[i]:
            return False
        self.board[i] = mark
        for a, b, c in WIN_LINES:
            if self.board[a] and self.board[a] == self.board[b] == self.board[c]:
                self.over = True
                self.winner = mark
                self.win_cells = (a, b, c)
                break
        else:
            if all(self.board):
                self.over = True
        if not self.over:
            self.turn = "O" if mark == "X" else "X"
        return True


# ----------------------------------------------------------------------------
# Part 2: the network monitor (measures RTT, packet loss and jitter)
# ----------------------------------------------------------------------------
class Monitor:
    ALPHA = 0.125    # weight of the newest RTT sample (same value TCP uses)
    BETA = 0.25      # weight used for the RTT deviation

    def __init__(self):
        self.lock = threading.Lock()
        # TCP round-trip time (all values in milliseconds)
        self.rtt = None
        self.est_rtt = None
        self.dev_rtt = 0.0
        self.timeout = None
        # UDP probes
        self.received = 0
        self.lost = 0
        self.highest_seq = -1
        self.outcomes = collections.deque(maxlen=50)   # last 50 probes: 1 = arrived, 0 = lost
        self.last_probe_time = None
        self.jitter = 0.0                              # seconds
        self.prev_probe = None

    def add_rtt(self, sample_ms):
        with self.lock:
            self.rtt = sample_ms
            if self.est_rtt is None:
                self.est_rtt = sample_ms
                self.dev_rtt = sample_ms / 2
            else:
                self.est_rtt = (1 - self.ALPHA) * self.est_rtt + self.ALPHA * sample_ms
                self.dev_rtt = (1 - self.BETA) * self.dev_rtt + self.BETA * abs(sample_ms - self.est_rtt)
            self.timeout = self.est_rtt + 4 * self.dev_rtt

    def add_probe(self, seq, send_time, arrival):
        """A numbered UDP probe arrived. Gaps in the numbers = lost packets."""
        with self.lock:
            self.last_probe_time = arrival
            if seq > self.highest_seq:
                gap = 0 if self.highest_seq < 0 else seq - self.highest_seq - 1
                self.lost += gap
                self.outcomes.extend([0] * min(gap, 50))
                self.outcomes.append(1)
                self.received += 1
                self.highest_seq = seq
                if self.prev_probe is not None:
                    # jitter = how much the gap between arrivals differs from the
                    # gap between sends (same idea as RFC 3550)
                    d = (arrival - self.prev_probe[0]) - (send_time - self.prev_probe[1])
                    self.jitter += (abs(d) - self.jitter) / 16
                self.prev_probe = (arrival, send_time)
            else:
                # an old probe arriving late (UDP may reorder packets)
                self.received += 1
                self.lost = max(0, self.lost - 1)

    def snapshot(self, now):
        with self.lock:
            total = self.received + self.lost
            window = list(self.outcomes)
            loss_now = 100.0 * window.count(0) / len(window) if window else 0.0
            if self.last_probe_time is not None and now - self.last_probe_time > 1.5:
                loss_now = 100.0          # nothing arrives at all any more
            return {"rtt": self.rtt, "est_rtt": self.est_rtt, "timeout": self.timeout,
                    "received": self.received, "lost": self.lost,
                    "loss_total": 100.0 * self.lost / total if total else 0.0,
                    "loss_now": loss_now, "jitter_ms": self.jitter * 1000}


# ----------------------------------------------------------------------------
# Part 3: the network (one TCP socket + one UDP socket)
# Background threads only put messages into a queue; the GUI reads the queue.
# (tkinter must only be touched from the main thread.)
# ----------------------------------------------------------------------------
class Network:
    def __init__(self, is_host, host_ip):
        self.is_host = is_host
        self.host_ip = host_ip
        self.events = queue.Queue()
        self.loss_pct = 0            # simulated UDP loss, set by the slider
        self.running = True
        self.alive = False           # True while the TCP connection is open
        self.monitor = Monitor()
        self.tcp_lock = threading.Lock()
        self.tcp = None
        self.server = None
        self.peer_ip = None
        self.my_udp_port = UDP_PORT_HOST if is_host else UDP_PORT_JOIN
        self.peer_udp_port = UDP_PORT_JOIN if is_host else UDP_PORT_HOST

        # --- UDP: no connection, just bind a port and start listening ---
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("0.0.0.0", self.my_udp_port))
        threading.Thread(target=self._udp_loop, daemon=True).start()

        # --- TCP: the host listens, the joiner connects (3-way handshake) ---
        if is_host:
            self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server.bind(("0.0.0.0", TCP_PORT))
            self.server.listen(1)
            threading.Thread(target=self._accept, daemon=True).start()
        else:
            threading.Thread(target=self._connect, daemon=True).start()

    # ----- TCP side -----
    def _accept(self):
        try:
            conn, addr = self.server.accept()
        except OSError:
            return
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # send small moves at once
        self.tcp = conn
        self.peer_ip = addr[0]
        self.alive = True
        self.events.put(("connected", None))
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        self._tcp_loop()

    def _connect(self):
        try:
            s = socket.create_connection((self.host_ip, TCP_PORT), timeout=5)
        except OSError as e:
            self.events.put(("error", f"Could not connect to {self.host_ip}:{TCP_PORT}\n\n"
                                      f"Is the host already running?\n({e})"))
            return
        s.settimeout(None)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.tcp = s
        self.peer_ip = self.host_ip
        self.alive = True
        self.events.put(("connected", None))
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        self._tcp_loop()

    def _tcp_loop(self):
        # TCP is a BYTE STREAM, not a list of messages (see the slides:
        # "counting bytes of data into bytestream (not segments!)").
        # One recv() may hold half a message or two messages, so every message
        # ends with "\n" and we cut the stream into lines ourselves.
        buf = ""
        while self.running:
            try:
                data = self.tcp.recv(1024)
            except OSError:
                break
            if not data:           # empty = the other side closed the connection
                break
            buf += data.decode("utf-8", errors="replace")
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                line = line.strip()
                if line.startswith(("PING ", "PONG ")):
                    self._monitor_message(line)       # for the monitor, not for the game
                elif line:
                    self.events.put(("tcp", line))
        self.alive = False
        if self.running:
            self.events.put(("disconnected", None))

    def send_tcp(self, line):
        try:
            with self.tcp_lock:       # the game and the monitor both send on this socket
                self.tcp.sendall((line + "\n").encode("utf-8"))
            return True
        except (OSError, AttributeError):
            return False

    # ----- UDP side -----
    def _udp_loop(self):
        while self.running:
            try:
                data, _addr = self.udp.recvfrom(1024)
            except ConnectionResetError:
                continue           # Windows: ICMP "port unreachable" from an earlier send
            except OSError:
                break
            arrival = time.perf_counter()
            if not self.running:
                break
            text = data.decode("utf-8", errors="replace").strip()
            if not text:
                continue           # ignore empty packets
            if random.random() * 100 < self.loss_pct:
                # "lost on the network": the receiver never sees this packet
                if not text.startswith("PROBE"):
                    self.events.put(("udp_lost", text))
            elif text.startswith("PROBE"):
                self._probe_message(text, arrival)
            else:
                self.events.put(("udp", text))

    # ----- network monitor helpers -----
    def _monitor_message(self, line):
        """PING <t>: answer at once with PONG <t>.  PONG <t>: we now know the round-trip time."""
        kind, _, stamp = line.partition(" ")
        if kind == "PING":
            self.send_tcp(f"PONG {stamp}")
        else:
            try:
                rtt_ms = (time.perf_counter() - float(stamp)) * 1000
            except ValueError:
                return
            self.monitor.add_rtt(rtt_ms)

    def _probe_message(self, text, arrival):
        parts = text.split()
        if len(parts) == 3:
            try:
                self.monitor.add_probe(int(parts[1]), float(parts[2]), arrival)
            except ValueError:
                pass

    def _monitor_loop(self):
        seq = 0
        while self.running and self.alive:
            self.send_udp(f"PROBE {seq} {time.perf_counter():.6f}")     # UDP: numbered probe
            if seq % 10 == 0:                                           # TCP: ping once a second
                self.send_tcp(f"PING {time.perf_counter():.6f}")
            seq += 1
            time.sleep(PROBE_INTERVAL)

    def send_udp(self, text):
        if not self.peer_ip:
            return
        try:
            self.udp.sendto(text.encode("utf-8"), (self.peer_ip, self.peer_udp_port))
        except OSError:
            pass                   # UDP does not care if it was delivered

    def close(self):
        self.running = False
        for s in (self.tcp, self.server, self.udp):
            if s is not None:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    s.close()
                except OSError:
                    pass


# ----------------------------------------------------------------------------
# Part 4: the window (tkinter)
# ----------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self, mode=None, host_ip="127.0.0.1"):
        super().__init__()
        self.title("TCP + UDP Tic-Tac-Toe")
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.net = None
        self.game = TicTacToe()
        self.connected = False
        self.dead = False
        self.start_frame = None
        self.rtt_hist = collections.deque(maxlen=60)    # last 60 seconds for the graphs
        self.loss_hist = collections.deque(maxlen=60)
        self.last_cursor_sent = 0.0
        self.opp_seen = 0.0
        self.react_job = None
        if mode is None:
            self.show_start()
        else:
            self.start(mode, host_ip)

    # ----- start screen -----
    def show_start(self):
        f = tk.Frame(self, padx=30, pady=25)
        f.pack()
        self.start_frame = f
        tk.Label(f, text="TCP + UDP Tic-Tac-Toe", font=("Arial", 16, "bold")).pack(pady=(0, 12))
        tk.Button(f, text="Host a game (you are X)", width=26,
                  command=lambda: self.start("host", "127.0.0.1")).pack(pady=4)
        tk.Label(f, text="Host's IP address (to join):").pack(pady=(14, 0))
        self.ip_entry = tk.Entry(f, justify="center")
        self.ip_entry.insert(0, "127.0.0.1")
        self.ip_entry.pack()
        tk.Button(f, text="Join a game (you are O)", width=26,
                  command=lambda: self.start("join", self.ip_entry.get().strip() or "127.0.0.1")
                  ).pack(pady=4)

    def start(self, mode, host_ip):
        if self.start_frame is not None:
            self.start_frame.destroy()
            self.start_frame = None
        self.is_host = (mode == "host")
        self.me = "X" if self.is_host else "O"
        self.opp = "O" if self.is_host else "X"
        try:
            self.net = Network(self.is_host, host_ip)
        except OSError as e:
            messagebox.showerror("Network error",
                                 f"Could not open the sockets:\n{e}\n\n"
                                 "Is another copy of the game already using these ports?")
            self.dead = True
            self.destroy()
            return
        self.title(f"Tic-Tac-Toe - {'Host' if self.is_host else 'Joiner'} (you are {self.me})")
        self.geometry("+20+60" if self.is_host else "+700+60")
        self.build_ui()
        self.log(f"UDP socket open on port {self.net.my_udp_port}", "udp")
        if self.is_host:
            self.log(f"TCP server listening on port {TCP_PORT}...", "tcp")
        else:
            self.log(f"TCP connecting to {host_ip}:{TCP_PORT}...", "tcp")
        self.redraw()
        self.update_status()
        self.poll()
        self.monitor_tick()

    # ----- building the window -----
    def build_ui(self):
        left = tk.Frame(self, padx=10, pady=10)
        left.grid(row=0, column=0, sticky="n")
        right = tk.Frame(self, padx=10, pady=10)
        right.grid(row=0, column=1, sticky="n")

        self.status = tk.Label(left, text="", font=("Arial", 13, "bold"))
        self.status.pack(pady=(0, 6))
        self.canvas = tk.Canvas(left, width=BOARD, height=BOARD, bg="white",
                                highlightthickness=1, highlightbackground="#888")
        self.canvas.pack()
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.bind("<Motion>", self.on_motion)

        self.react_label = tk.Label(left, text="", font=("Arial", 14, "bold"), fg=UDP_COLOR)
        self.react_label.pack(pady=4)
        tk.Label(left, text="Send a reaction (UDP):").pack()
        row = tk.Frame(left)
        row.pack(pady=3)
        for word in REACTIONS:
            tk.Button(row, text=word, width=6,
                      command=lambda w=word: self.send_reaction(w)).pack(side="left", padx=2)
        tk.Button(left, text="New game", command=self.new_game).pack(pady=(8, 0))

        tk.Label(right, text="TCP = game moves (reliable, in order)", fg=TCP_COLOR,
                 font=("Arial", 10, "bold")).pack(anchor="w")
        tk.Label(right, text="UDP = cursor + reactions (fast, may be lost)", fg=UDP_COLOR,
                 font=("Arial", 10, "bold")).pack(anchor="w")
        self.loss_scale = tk.Scale(right, from_=0, to=100, orient="horizontal", length=320,
                                   label="Simulated UDP packet loss (%)", command=self.on_loss)
        self.loss_scale.pack(pady=(10, 0))
        tk.Label(right, text="Network monitor (TCP ping 1/s, UDP probes 10/s)",
                 font=("Arial", 10, "bold")).pack(anchor="w", pady=(10, 0))
        self.mon_label = tk.Label(right, text="waiting for the connection...", justify="left",
                                  anchor="w", font=("Courier", 9))
        self.mon_label.pack(anchor="w")
        self.rtt_graph = tk.Canvas(right, width=GRAPH_W, height=GRAPH_H, bg="white",
                                   highlightthickness=1, highlightbackground="#888")
        self.rtt_graph.pack(pady=(4, 0))
        self.loss_graph = tk.Canvas(right, width=GRAPH_W, height=GRAPH_H, bg="white",
                                    highlightthickness=1, highlightbackground="#888")
        self.loss_graph.pack(pady=(4, 0))
        self.logbox = tk.Text(right, width=46, height=7, state="disabled",
                              font=("Courier", 9), wrap="word")
        self.logbox.pack(pady=(6, 0))
        self.logbox.tag_config("tcp", foreground=TCP_COLOR)
        self.logbox.tag_config("udp", foreground=UDP_COLOR)
        self.logbox.tag_config("lost", foreground="#c01c28")
        self.logbox.tag_config("err", foreground="#c01c28")
        self.logbox.tag_config("info", foreground="#555555")

    def log(self, msg, tag="info"):
        self.logbox.config(state="normal")
        self.logbox.insert("end", f"{time.strftime('%H:%M:%S')}  {msg}\n", tag)
        self.logbox.see("end")
        self.logbox.config(state="disabled")

    # ----- drawing -----
    def redraw(self):
        c = self.canvas
        c.delete("board")
        g = self.game
        for i in g.win_cells:
            x, y = (i % 3) * CELL, (i // 3) * CELL
            c.create_rectangle(x, y, x + CELL, y + CELL, fill="#d3f9d8", outline="", tags="board")
        for k in (1, 2):
            c.create_line(k * CELL, 0, k * CELL, BOARD, fill="#888", width=2, tags="board")
            c.create_line(0, k * CELL, BOARD, k * CELL, fill="#888", width=2, tags="board")
        for i, mark in enumerate(g.board):
            if not mark:
                continue
            x, y = (i % 3) * CELL, (i // 3) * CELL
            if mark == "X":
                c.create_line(x + 20, y + 20, x + 80, y + 80, width=8, fill=COLORS["X"], tags="board")
                c.create_line(x + 80, y + 20, x + 20, y + 80, width=8, fill=COLORS["X"], tags="board")
            else:
                c.create_oval(x + 20, y + 20, x + 80, y + 80, width=8, outline=COLORS["O"], tags="board")
        c.tag_raise("opp")

    def update_status(self):
        g = self.game
        if not self.connected:
            text = "Waiting for opponent..." if self.is_host else "Connecting..."
        elif g.over:
            text = "Draw!" if g.winner is None else ("You win!" if g.winner == self.me else "You lose")
        elif g.turn == self.me:
            text = f"Your turn ({self.me})"
        else:
            text = "Opponent's turn"
        self.status.config(text=text)

    # ----- things the player does -----
    def on_click(self, e):
        if not self.connected or self.game.over or self.game.turn != self.me:
            return
        col, row = e.x // CELL, e.y // CELL
        if not (0 <= col < 3 and 0 <= row < 3):
            return
        i = row * 3 + col
        if self.game.play(i, self.me):
            self.net.send_tcp(f"MOVE {i}")
            self.log(f"TCP -> MOVE {i}", "tcp")
            self.redraw()
            self.update_status()

    def on_motion(self, e):
        now = time.time()
        if self.connected and now - self.last_cursor_sent > 0.05:   # max 20 per second
            self.last_cursor_sent = now
            self.net.send_udp(f"CURSOR {e.x} {e.y}")

    def send_reaction(self, word):
        if not self.connected:
            return
        self.net.send_udp(f"REACT {word}")
        self.log(f"UDP -> REACT {word}  (sent, no guarantee)", "udp")

    def new_game(self):
        if not self.connected:
            return
        self.net.send_tcp("RESET")
        self.log("TCP -> RESET", "tcp")
        self.reset_game()

    def reset_game(self):
        self.game.reset()
        self.redraw()
        self.update_status()

    def on_loss(self, value):
        self.net.loss_pct = int(float(value))

    # ----- reading what the network threads put in the queue -----
    def poll(self):
        if self.dead:
            return
        self.after(30, self.poll)
        try:
            while True:
                kind, data = self.net.events.get_nowait()
                self.handle(kind, data)
        except queue.Empty:
            pass
        if self.opp_seen and time.time() - self.opp_seen > 1.5:
            self.canvas.delete("opp")
            self.opp_seen = 0.0

    def handle(self, kind, data):
        if kind == "connected":
            self.connected = True
            self.log("TCP connection established (handshake done)", "tcp")
            self.update_status()
        elif kind == "disconnected":
            if self.connected:
                self.connected = False
                self.log("TCP connection closed by the opponent", "err")
                self.status.config(text="Opponent left")
        elif kind == "error":
            messagebox.showerror("Connection problem", data)
            self.close()
        elif kind == "tcp":
            self.handle_tcp(data)
        elif kind == "udp":
            self.handle_udp(data)
        elif kind == "udp_lost":
            if data.startswith("REACT"):
                self.log(f"UDP x {data}  LOST (UDP never resends)", "lost")

    def handle_tcp(self, line):
        parts = line.split()
        if parts[0] == "MOVE" and len(parts) == 2 and parts[1].isdigit():
            i = int(parts[1])
            if self.game.play(i, self.opp):
                self.log(f"TCP <- MOVE {i}  (arrived, in order)", "tcp")
                self.redraw()
                self.update_status()
            else:
                self.log(f"TCP <- illegal MOVE {i} ignored", "err")
        elif parts[0] == "RESET":
            self.log("TCP <- RESET (new game)", "tcp")
            self.reset_game()

    def handle_udp(self, text):
        parts = text.split()
        if not parts:
            return
        if parts[0] == "CURSOR" and len(parts) == 3:
            try:
                x, y = int(parts[1]), int(parts[2])
            except ValueError:
                return
            self.canvas.delete("opp")
            self.canvas.create_oval(x - 7, y - 7, x + 7, y + 7, fill=COLORS[self.opp],
                                    outline="black", tags="opp")
            self.opp_seen = time.time()
        elif parts[0] == "REACT" and len(parts) >= 2:
            word = text[6:26]
            self.log(f"UDP <- REACT {word}", "udp")
            self.react_label.config(text=f"Opponent: {word}")
            if self.react_job is not None:
                self.after_cancel(self.react_job)
            self.react_job = self.after(2000, lambda: self.react_label.config(text=""))

    # ----- network monitor panel -----
    def monitor_tick(self):
        """Once per second: read the measurements, update the numbers and the graphs."""
        if self.dead:
            return
        self.after(1000, self.monitor_tick)
        if not self.connected:
            return
        m = self.net.monitor.snapshot(time.perf_counter())
        total = m["received"] + m["lost"]
        if m["rtt"] is None:
            rtt_text = "waiting..."
        else:
            rtt_text = f"{m['rtt']:.2f} ms (avg {m['est_rtt']:.2f}, timeout {m['timeout']:.2f})"
        self.mon_label.config(text=(
            f"TCP RTT: {rtt_text}\n"
            f"UDP loss: {m['loss_now']:.0f}% now, {m['lost']} of {total} lost ({m['loss_total']:.1f}%)\n"
            f"UDP jitter: {m['jitter_ms']:.2f} ms"))
        if m["rtt"] is not None:
            self.rtt_hist.append(m["rtt"])
        self.loss_hist.append(m["loss_now"])
        self.draw_graph(self.rtt_graph, self.rtt_hist, "TCP RTT (ms), last 60 s", TCP_COLOR)
        self.draw_graph(self.loss_graph, self.loss_hist, "UDP loss (%), last 60 s", UDP_COLOR, 100)

    def draw_graph(self, canvas, data, title, color, fixed_max=None):
        canvas.delete("all")
        values = list(data)
        top = fixed_max or max(1.0, max(values, default=0) * 1.3)
        canvas.create_text(4, 2, anchor="nw", text=f"{title}   max {top:.1f}",
                           fill="#555555", font=("Arial", 8))
        if len(values) >= 2:
            step = GRAPH_W / (data.maxlen - 1)
            points = []
            for n, v in enumerate(values):
                points += [n * step, GRAPH_H - 4 - min(v, top) / top * (GRAPH_H - 20)]
            canvas.create_line(*points, fill=color, width=2)

    def close(self):
        self.dead = True
        if self.net is not None:
            self.net.close()
        self.destroy()


# ----------------------------------------------------------------------------
if __name__ == "__main__":
    mode, ip = None, "127.0.0.1"
    args = sys.argv[1:]
    if args:
        mode = args[0].lower()
        if mode not in ("host", "join"):
            print("Usage:  python tictactoe.py host")
            print("        python tictactoe.py join [host-ip]")
            sys.exit(1)
        if len(args) > 1:
            ip = args[1]
    app = App(mode, ip)
    if not app.dead:
        app.mainloop()
