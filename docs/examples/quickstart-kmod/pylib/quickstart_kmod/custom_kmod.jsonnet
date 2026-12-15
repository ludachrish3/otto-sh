// The customization as a project declares it, in .otto/products.jsonnet.
[
  {
    name: 'qs_wordcount',
    class: 'quickstart_kmod.custom_kmod:WordcountWithData',
    artifact: 'module/qs_wordcount.ko',
    stage_dir: '/tmp',
    data_file: '/lib/firmware/qs_wordcount.bin',
    data_dir: '/opt/qs_wordcount',
  },
]
