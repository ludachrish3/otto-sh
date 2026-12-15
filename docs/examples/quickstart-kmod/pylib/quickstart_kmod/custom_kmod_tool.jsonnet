// The customization as a project declares it, in .otto/dev_tools.jsonnet.
[
  {
    name: 'test_driver',
    class: 'quickstart_kmod.custom_kmod_tool:OpenTestDriver',
    artifact: 'build/test_driver.ko',
    stage_dir: '/tmp',
  },
]
