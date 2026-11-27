"""User interaction. The repair code never calls input()/print() directly, so that the same
logic runs interactively, scripted (tests) or with --yes for the non-critical questions.

Critical questions (anything that erases or writes flash) always need a typed confirmation
word; --yes does not answer them.
"""
from __future__ import annotations

import sys
import time

from .errors import UserAbort


class UI:
    def info(self, msg: str = "") -> None: ...
    def warn(self, msg: str) -> None: ...
    def step(self, title: str) -> None: ...
    def confirm(self, question: str, default: bool = False) -> bool: ...
    def critical(self, question: str, word: str) -> bool: ...
    def replug(self, reason: str) -> None: ...
    def progress(self, label: str, done: int, total: int) -> None: ...
    def choose(self, question: str, options: list[str], default: int = 0) -> int: ...

    def require(self, question: str, default: bool = False) -> None:
        if not self.confirm(question, default):
            raise UserAbort("aborted by user")

    def require_critical(self, question: str, word: str) -> None:
        if not self.critical(question, word):
            raise UserAbort("aborted by user (nothing was written in this step)")


class ConsoleUI(UI):
    def __init__(self, assume_yes: bool = False, stream=None):
        self.assume_yes = assume_yes
        self._stream = stream
        self._p_label = None
        self._p_t0 = 0.0
        self._p_last = 0.0
        self.interactive = sys.stdin.isatty()

    @property
    def out(self):
        return self._stream or sys.stdout

    def _end_progress(self) -> None:
        if self._p_label is not None:
            self.out.write("\n")
            self._p_label = None

    def info(self, msg: str = "") -> None:
        self._end_progress()
        print(msg, file=self.out, flush=True)

    def warn(self, msg: str) -> None:
        self._end_progress()
        print(f"WARNING: {msg}", file=self.out, flush=True)

    def step(self, title: str) -> None:
        self._end_progress()
        print(f"\n== {title} ==", file=self.out, flush=True)

    def _ask(self, prompt: str) -> str:
        self._end_progress()
        try:
            return input(prompt)
        except EOFError:
            raise UserAbort("no input available (run interactively)")

    def confirm(self, question: str, default: bool = False) -> bool:
        if self.assume_yes:
            self.info(f"{question} [yes, --yes]")
            return True
        ans = self._ask(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
        return default if not ans else ans in ("y", "yes", "j", "ja")

    def critical(self, question: str, word: str) -> bool:
        self.info("")
        self.info("!" * 72)
        for line in question.splitlines():
            self.info(f"! {line}")
        self.info("!" * 72)
        ans = self._ask(f"Type {word} to continue, anything else aborts: ").strip()
        return ans == word

    def replug(self, reason: str) -> None:
        self.info("")
        self.info(f">>> {reason}")
        self.info(">>> Unplug the dongle, wait 3 seconds, plug it back in.")
        if self.interactive:
            self._ask(">>> Press Enter when it is plugged in again ...")

    def choose(self, question: str, options: list[str], default: int = 0) -> int:
        self.info(question)
        for i, o in enumerate(options, 1):
            self.info(f"  {i}) {o}")
        if self.assume_yes:
            self.info(f"-> {default + 1} [--yes]")
            return default
        while True:
            ans = self._ask(f"Choice [{default + 1}]: ").strip()
            if not ans:
                return default
            if ans.isdigit() and 1 <= int(ans) <= len(options):
                return int(ans) - 1

    def progress(self, label: str, done: int, total: int) -> None:
        now = time.monotonic()
        if label != self._p_label:
            self._end_progress()
            self._p_label, self._p_t0 = label, now
        if now - self._p_last < 0.5 and done < total:
            return
        self._p_last = now
        el = now - self._p_t0
        eta = (el / done * (total - done)) if done else 0
        pct = 100 * done / total if total else 100
        self.out.write(f"\r{label}: {done}/{total} bytes ({pct:5.1f}%)  "
                       f"elapsed {el / 60:4.1f} min, left ~{eta / 60:4.1f} min ")
        self.out.flush()
        if done >= total:
            self._end_progress()


class ScriptedUI(UI):
    """For tests: answers from a dict of substrings, records everything."""

    def __init__(self, answers: dict | None = None, critical_ok: bool = True, on_replug=None):
        self.answers = answers or {}
        self.critical_ok = critical_ok
        self.on_replug = on_replug
        self.log: list[str] = []
        self.criticals: list[str] = []
        self.replugs = 0

    def info(self, msg: str = "") -> None:
        self.log.append(msg)

    def warn(self, msg: str) -> None:
        self.log.append("WARNING: " + msg)

    def step(self, title: str) -> None:
        self.log.append("== " + title)

    def confirm(self, question: str, default: bool = False) -> bool:
        self.log.append("? " + question)
        for k, v in self.answers.items():
            if k in question:
                return v
        return True

    def critical(self, question: str, word: str) -> bool:
        self.criticals.append(question)
        ok = self.critical_ok(question) if callable(self.critical_ok) else self.critical_ok
        return ok

    def replug(self, reason: str) -> None:
        self.replugs += 1
        self.log.append("REPLUG " + reason)
        if self.on_replug:
            self.on_replug()

    def choose(self, question: str, options: list[str], default: int = 0) -> int:
        return default

    def progress(self, label: str, done: int, total: int) -> None:
        pass
