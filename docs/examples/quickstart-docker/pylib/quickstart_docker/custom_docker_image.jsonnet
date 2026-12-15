// The customization as a project declares it, in .otto/products.jsonnet.
[
  {
    name: 'banner',
    class: 'quickstart_docker.custom_docker_image:CheckedBanner',
    image: 'quickstart-banner:latest',
    container_name: 'quickstart-banner',
  },
]
