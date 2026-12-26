"""What the backends share (``_base.py``). Each backend is a file of its
vendor's adapter (``vendors/<name>/``); ``claude_p.py`` and ``codex_exec.py``
here are their old paths.

Don't import from here directly in user code; use ``agent_sdk.get_backend(name)``
instead so backends stay swappable.
"""
