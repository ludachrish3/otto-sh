// The customization as a project declares it, in .otto/dev_tools.jsonnet.
[
  {
    name: 'otto_kmodcov',
    class: 'quickstart_kmod.custom_kmodcov_tool:LoggedKmodcov',
    artifact: 'build/kmodcov/lib/otto_kmodcov.ko',
    source: 'third_party/otto_kmodcov',
    stage_dir: '/tmp',
  },
]
