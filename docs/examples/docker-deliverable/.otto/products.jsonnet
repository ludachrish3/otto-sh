[
  // The stack is a product of docker-host: `otto run install` builds the image,
  // stages the compose file and brings the stack up; cleanup takes it down.
  {
    name: 'api-stack',
    kind: 'docker_compose',
    use_case: 'deliverable',
    env_files: ['docker/api/deliverable.env'],
    match: { id: 'docker-host' },
  },
  // The agent is an ordinary shell product of the api container, the lab host
  // docker-host.deliverable.api. Its cov_dir is under /cov, the directory the
  // compose file mounts. It is built with coverage on (instrumented). Its install
  // runs it once with coverage on, so there are counters to fetch right after an
  // install; in your project, your tests run it.
  {
    name: 'agent',
    kind: 'shell',
    artifact: 'build/agent',
    stage_dir: '/opt/deliverable',
    instrumented: true,
    cov_dir: '/cov/agent',
    install: 'GCOV_PREFIX={cov_dir} GCOV_PREFIX_STRIP={gcov_prefix_strip} /opt/deliverable/agent',
    check: 'test -x /opt/deliverable/agent',
    uninstall: 'rm -f /opt/deliverable/agent',
    match: { id: 'docker-host\\.deliverable\\.api' },
  },
]
