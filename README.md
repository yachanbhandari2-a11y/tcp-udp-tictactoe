# TCP + UDP Tic-Tac-Toe Duel

A two-player Tic-Tac-Toe game for the Computer Networks course (Week 11).
It uses TCP and UDP at the same time:

- TCP: game moves (must arrive, in order)
- UDP: live mouse cursor and quick reactions (fast, can be lost)
- Network monitor: TCP round-trip time, UDP packet loss and jitter, with live graphs
- A slider simulates UDP packet loss so you can see the difference between TCP and UDP

## Requirements
Python 3 with tkinter (included in the normal Windows and Mac installers). No other installs.

## How to run
Open two terminals in the folder with the file.

Terminal 1 (start this first):
    python tictactoe.py host

Terminal 2:
    python tictactoe.py join

Two game windows open. Click cells to play, move the mouse over the board,
use the reaction buttons, and try the packet loss slider.

## Author
Yachan Bhandari (26014490). Built with the help of Claude (Anthropic's AI assistant).