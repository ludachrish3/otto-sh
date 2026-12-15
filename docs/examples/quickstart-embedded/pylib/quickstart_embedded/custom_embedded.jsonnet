// The customization as a project declares it, in .otto/products.jsonnet.
[
  {
    name: 'mathops',
    class: 'quickstart_embedded.custom_embedded:StoppedMathops',
    artifact: 'build/ext/zephyr/mathops.stripped.llext',
    call_after_load: ['cov_init'],
    match: { loader: 'llext-hex' },
  },
]
