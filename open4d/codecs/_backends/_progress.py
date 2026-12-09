"""Render installer milestones and CMake target progress on a terminal."""

import re


class TerminalProgress:
    def __init__(self, stream):
        self.stream = stream
        self.pending = ""
        self.last = ""
        self.stage = ""
        self.completed = self.total = 0

    def write(self, text):
        lines = re.split(r"[\r\n]", self.pending + text)
        self.pending = lines.pop()
        for line in lines:
            if line.startswith("Installing "):
                print(line, file=self.stream, flush=True)
            milestone = re.match(r"^\[(\d+)/(\d+) steps\] (.+)", line)
            if milestone:
                done, total, self.stage = milestone.groups()
                self.completed, self.total = int(done), int(total)
                self.draw(self.completed, self.total, f"{done}/{total} steps | {self.stage}")
            elif self.stage.startswith("Running "):
                target = re.match(r"^\[\s*(\d+)%\]", line)
                if target:
                    percent = int(target[1])
                    self.draw(percent, 100, f"{percent:3}% | CMake target")
            elif self.stage.startswith("Fetching "):
                transfer = re.match(r"^(Receiving objects|Resolving deltas):\s*(\d+)%", line)
                if transfer:
                    percent = int(transfer[2])
                    self.draw(percent, 100, f"{percent:3}% | {self.stage}: {transfer[1]}")

    def draw(self, done, total, label):
        filled = min(20, 20 * done // total)
        line = f"[{'#' * filled}{'-' * (20 - filled)}] {label}"
        if line != self.last:
            self.stream.write("\r" + line.ljust(len(self.last)))
            self.stream.flush()
            self.last = line

    def finish(self):
        self.write("\n")
        if self.last:
            print(file=self.stream, flush=True)
