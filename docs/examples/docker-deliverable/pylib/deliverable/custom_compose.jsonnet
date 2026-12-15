// The customization as a project declares it, in .otto/products.jsonnet.
[
  {
    name: 'api-stack',
    class: 'deliverable.custom_compose:PrunedStack',
    use_case: 'deliverable',
    image: 'deliverable-api:latest',
    match: { id: 'docker-host' },
  },
]
