import sys
import types
import os

if os.name != 'posix':
    if 'fcntl' not in sys.modules:
        fcntl = types.ModuleType('fcntl')
        fcntl.LOCK_EX = fcntl.LOCK_NB = fcntl.LOCK_UN = 0
        fcntl.flock = lambda *args, **kwargs: None
        sys.modules['fcntl'] = fcntl
    # These modules only run against the POSIX knowledge runtime (dir_fd, O_NOFOLLOW, symlinks).
    collect_ignore = ['test_admin.py', 'test_ai.py', 'test_company_spaces.py', 'test_eval_conversations.py',
                      'test_evaluation.py', 'test_export.py', 'test_http.py', 'test_kb.py', 'test_models.py',
                      'test_project_keys.py', 'test_upgrade.py', 'test_workflow.py']
