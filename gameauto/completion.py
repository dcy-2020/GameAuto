"""Date-scoped NTE completion records for one explicitly named local profile."""
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

from .models import Status
from .storage import atomic_json


class NTECompletion:
    def __init__(self, config, today=None):
        self.config = config
        self.today = today or (lambda: datetime.now().astimezone().date().isoformat())
        self.path = Path(config['report_log_path']) / 'nte_completion.json'

    def profile(self):
        identity = [self.config.get('nte_account_profile', ''),
                    os.path.normcase(self.config['oknte_exe']),
                    os.path.normcase(self.config['nte_game_exe'])]
        if self.config.get('nte_furniture_not_fully_unlocked', False):
            identity.append('nte_furniture_not_fully_unlocked')
        app = Path(self.config['oknte_path']) / 'data/apps' / Path(self.config['oknte_exe']).stem / 'working/configs'
        # Selection/account changes invalidate the completion record. Persist
        # hashes only; account configuration and credentials never leave files.
        for name in ('DailyRoutineTask.json', 'DailyRoutineTaskConfigs.json', 'AutoLoginTask.json'):
            file = app / name
            identity.append(hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else '')
        return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode('utf-8')).hexdigest()

    def read(self):
        if not self.path.is_file():
            return None
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return None
        names = data.get('completed', [])
        if (data.get('version') != 1 or data.get('date') != self.today()
                or data.get('profile') != self.profile()
                or not isinstance(names, list) or not 1 <= len(names) <= 256
                or any(not isinstance(name, str) or not name for name in names)):
            return None
        return data

    def record(self, result):
        states = result.subtask_status
        if (result.status != Status.SUCCESS or not result.subtask_plan_confirmed
                or not states or any(state not in ('success', 'skipped') for state in states.values())):
            return False
        names = [name for name, state in states.items() if state == 'success']
        if not names:
            return False
        self.confirm(names, source='engine')
        return True

    def confirm(self, names, source='user'):
        names = list(dict.fromkeys(names))
        if not names or len(names) > 256 or any(not isinstance(name, str) or not name or len(name) > 200 for name in names):
            raise ValueError('Invalid completed NTE task names')
        atomic_json(self.path, {'version': 1, 'date': self.today(),
                    'profile': self.profile(), 'completed': names, 'source': source})
