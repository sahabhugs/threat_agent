"""Protect input identities and publish JSON artifacts without truncating aliases."""
import json
import os
from pathlib import Path
import tempfile


def ensure_distinct_output(output, inputs):
    output = Path(output)
    for source in inputs:
        source = Path(source)
        if output.resolve() == source.resolve() or (output.exists() and output.samefile(source)):
            raise ValueError('output must not overwrite any input or hard-linked input alias')


def write_json_artifact(output, document, inputs):
    output, inputs = Path(output), tuple(Path(path) for path in inputs)
    ensure_distinct_output(output, inputs)
    serialized = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n'
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                         prefix='.' + output.name + '.', suffix='.tmp',
                                         dir=str(output.parent), delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        ensure_distinct_output(output, inputs)
        # Replace only the output directory entry, never truncate its target inode.
        os.replace(str(temporary), str(output))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
