"""Declarative integrations. Keep third-party CLI details out of the runner."""
from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class GameSpec:
    key: str
    label: str
    prefix: str
    attempts_key: str
    game_exe_key: str
    window_words: tuple[str, ...]

    def external_accounts(self, cfg):
        return self.key == "ww" and cfg["okww_run_mode"] == 2 and cfg["ww_account_strategy"] == "external"

    def companion_paths(self, cfg):
        if self.key not in ("ef", "nte") or not cfg[self.game_exe_key]:
            return ()
        game = Path(cfg[self.game_exe_key]).resolve()
        if self.key == "ef":
            games = next((parent for parent in game.parents if parent.name.lower() == "games"), None)
            if games is None:
                return ()
            launcher = games.parent
            paths = [launcher / "Launcher.exe"]
            # Hypergryph keeps its runtime in version directories. Include old
            # versions too, since their web helpers may outlive an update.
            for version in sorted(launcher.glob("*")):
                if re.fullmatch(r"\d+(?:\.\d+){1,3}", version.name) and version.is_dir():
                    paths.extend(version / name for name in
                                 ("Launcher.exe", "Games.exe", "QtWebEngineProcess.exe"))
            return tuple(str(path) for path in paths)
        # Official NTE launchers live beside Client, rather than beneath the
        # game binary. Restrict cleanup to this configured installation.
        client = next((parent for parent in game.parents if parent.name.lower() == "client"), None)
        if client is None:
            return ()
        launcher = client.parent / "NTELauncher"
        return tuple(str(launcher / name) for name in
                     ("NTEGame.exe", "NTELauncher.exe", "NTEBrowser.exe", "NTEWebBooster.exe"))

    def command(self, cfg):
        exe = cfg[self.prefix + "_exe"]
        if self.key == "ef":
            return [exe, "--autostart", "--instance", cfg["maaend_instance"], "--quit-after-run"]
        mode = 2 if self.key == "nte" else (cfg["okww_run_mode"] if cfg["ww_account_strategy"] == "engine" else 1)
        task = str(mode)
        if self.key == 'ww':
            from .ww import supports_named_tasks
            if supports_named_tasks(cfg):
                task = 'MultiAccountDailyTask' if mode == 2 else 'DailyTask'
        command = [exe, "-t", task]
        # -e tells ok-ww to kill the game as well as exit its own app. External
        # switching needs the client alive until the entire account sequence ends.
        if not self.external_accounts(cfg):
            command.append("-e")
        return command

    def log_files(self, cfg):
        directory = Path(cfg[self.prefix + "_log_dir"])
        if self.key == "ef":
            # MaaEnd task sessions are YYYY-MM-DD[-N].log. Framework rotation
            # and service logs must never enter the completion parser.
            return sorted((p for p in directory.glob("*.log")
                           if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:-\d+)?\.log", p.name)), key=lambda p: p.name)
        return [directory / "ok-script.log"]


GAMES = (
    GameSpec("ww", "鸣潮", "okww", "ww_max_retries", "ww_game_exe", ("鸣潮", "wuthering")),
    GameSpec("ef", "终末地", "maaend", "ef_max_retries", "ef_game_exe", ("终末地", "endfield")),
    GameSpec("nte", "异环", "oknte", "nte_max_retries", "nte_game_exe", ("异环", "nte", "htgame")),
)
