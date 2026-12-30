"""Deliberately visually driven Tk showcase window for Desktop Agent demos."""

import argparse
import tkinter as tk


DARK_BG = "#17212d"
ORANGE = "#e89b2b"
GREEN_BG = "#1ea85a"
DARK_GREEN = "#0d6c3a"
TEXT = "#f4f7fb"


class ShowcaseApp:
    def __init__(self, title):
        self.root = tk.Tk()
        self.root.title(title)
        self.root.geometry("1000x800+300+200")
        self.root.resizable(True, True)
        self.activated = False
        self.count = 0
        self.width = 1000
        self.height = 800
        self.button_bbox = (340, 360, 660, 478)
        self.canvas = tk.Canvas(
            self.root,
            background=DARK_BG,
            highlightthickness=0,
            borderwidth=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.bind("<Configure>", self.on_resize)
        self.root.bind("r", lambda _event: self.reset())
        self.root.bind("<Escape>", lambda _event: self.root.destroy())
        self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        width = max(620, int(self.width))
        height = max(460, int(self.height))
        center_x = width // 2
        center_y = max(330, min(height - 170, height // 2 + 40))
        left, top, right, bottom = (
            center_x - 160,
            center_y - 59,
            center_x + 160,
            center_y + 59,
        )
        self.button_bbox = (left, top, right, bottom)
        background = GREEN_BG if self.activated else DARK_BG
        c.configure(background=background)
        c.create_text(
            32,
            28,
            anchor="nw",
            text="LOCAL VISUAL EVIDENCE DEMO",
            fill=TEXT,
            font=("Segoe UI", 17, "bold"),
        )
        c.create_text(
            32,
            68,
            anchor="nw",
            text="Self-painted canvas • no useful button automation id",
            fill="#b8c5d6",
            font=("Segoe UI", 10),
        )
        c.create_rectangle(
            32,
            104,
            width - 32,
            154,
            fill="#243244",
            outline="#3b4c64",
            width=2,
        )
        c.create_text(
            center_x,
            129,
            text=(
                "STATE: CONFIRMED — CHANGE OBSERVED"
                if self.activated
                else "STATE: WAITING FOR VISUAL INPUT"
            ),
            fill=TEXT,
            font=("Segoe UI", 12, "bold"),
        )
        c.create_rectangle(
            left,
            top,
            right,
            bottom,
            fill=DARK_GREEN if self.activated else ORANGE,
            outline="#fff3c4" if not self.activated else "#75f0ad",
            width=4,
        )
        c.create_text(
            center_x,
            top + 38,
            text="CLICK RECEIVED" if self.activated else "ARM / VERIFY",
            fill=TEXT,
            font=("Segoe UI", 22, "bold"),
        )
        c.create_text(
            center_x,
            top + 80,
            text="visual center target",
            fill="#fff7df" if not self.activated else "#d8ffe9",
            font=("Segoe UI", 11),
        )
        c.create_text(
            32,
            height - 55,
            anchor="nw",
            text="Press R to reset • Esc to close",
            fill="#a8b6c8",
            font=("Segoe UI", 10),
        )
        c.create_text(
            width - 32,
            height - 55,
            anchor="ne",
            text="activations: %d" % self.count,
            fill="#a8b6c8",
            font=("Segoe UI", 10),
        )

    def on_click(self, event):
        left, top, right, bottom = self.button_bbox
        if left <= event.x <= right and top <= event.y <= bottom:
            self.activated = True
            self.count += 1
            self.draw()

    def on_resize(self, event):
        if event.widget is not self.canvas:
            return
        if event.width != self.width or event.height != self.height:
            self.width = event.width
            self.height = event.height
            self.draw()

    def reset(self):
        self.activated = False
        self.draw()

    def run(self):
        self.root.mainloop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--title", default="Visual Evidence Demo")
    args = parser.parse_args()
    ShowcaseApp(args.title).run()


if __name__ == "__main__":
    main()
