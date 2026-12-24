"""The montage task's part of the team Compose stack (core/tools/gen_compose_prod.py).

Workers start in /app, the team repository, through DeepSWE's worker entrypoint. The trip's folder, its index and
the music are mounted read-only and the film's folder writable, all at their paths on the host, so that a
project the team saves opens on the owner's own computer.
"""

PROFILE = dict(
    board='montage',
    channel='film',
    brief='${AGENSH_PROMPT_DIR:?}/benchmark_brief.txt',
    agent_entrypoint=['/opt/agensh/deepswe_entrypoint.sh'],
    agent_mounts=[
        '${MONTAGE_MEDIA:?}:${MONTAGE_MEDIA:?}:ro',
        '${MONTAGE_INDEX:?}:${MONTAGE_INDEX:?}:ro',
        '${MONTAGE_MUSIC:?}:${MONTAGE_MUSIC:?}:ro',
        '${MONTAGE_SHARED:?}:${MONTAGE_SHARED:?}',
    ],
    agent_environment={
        'DEEPSWE_MODE': 'team',
        'DEEPSWE_BASE_COMMIT': '${DEEPSWE_BASE_COMMIT:?}',
        'DEEPSWE_REPO_URL': 'http://gitea:3000/${ORG_NAME}/main.git',
        'AGENT_WORKSPACE': '/app',
        'AGENT_WORKSPACE_KEEP_IGNORED': 'true',
    },
    archive_ignored='false',
    router_environment={'AGENT_WORKSPACE': '/app'},
    host_gateway=False,
    subscription=True,
)
