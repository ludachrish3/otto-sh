// bed2: the second lab bed, slim (scripts/beds.py; docs/contributing.md, "Two beds").
//
// bed2's VMs answer on tech1's addresses, on their own network, so its hosts are
// tech1's test1, test2 and test3 exactly as ../tech1/lab.jsonnet writes them, and
// every test, fixture project and capture that names them means bed2 when it runs
// on bed2's network (`scripts/bed_netns.py exec bed2 -- ...`). This file is the
// bed's cell: its lease, what its reap and health check reach, and the labs it
// carries, which decide the lanes it serves (gate_scope.BED_GOAL_LABS).
//
// Slim: the unix lab alone. test1 hosts no BusyBox guests (no `busybox` lab, no
// bbeth-1350 TAP) and there is no zephyr VM (no test4: no `embedded` or `chaos`
// lab). A full bed2 (OTTO_BED2=full in the Vagrantfile) is tech1's four VMs at the
// same addresses: its lab file is then a copy of ../tech1/lab.jsonnet.

local creds = [
  { login: 'vagrant', password: 'vagrant' },
  { login: 'test', password: 'Password1' },
];

local ubuntuVm(n, extra={}) = {
  name: 'test%d' % n,
  host:: {
    ip: '10.10.200.%d' % (10 + n),
    os_type: 'unix',
    valid_terms: ['ssh', 'telnet'],
    valid_transfers: ['scp', 'sftp', 'ftp', 'nc'],
    is_virtual: true,
    netem_capable: true,
    creds: creds,
    interfaces: {
      eth2: { ip: '192.168.1.%d' % (10 + n), subnet: '192.168.1.0/24' },
    },
  },
  hosts: [self.host],
} + extra;

local unixBed(shelf) = {
  host+: { site: 'lab-a', rack: 1, shelf: shelf, docker_capable: true },
};

{
  labs: {
    unix: {
      resources: ['test1', 'test2', 'test3'],
      metadata: { description: 'unix regression bed' },
    },
  },
  elements: [
    ubuntuVm(1, unixBed(3) + {
      labs: ['unix'],
      resources: ['test1-chassis'],
      metadata: { role: 'hub' },
    }),
    ubuntuVm(2, unixBed(3) + {
      labs: ['unix'],
      host+: {
        valid_terms: ['telnet', 'ssh', 'console'],
        valid_transfers: ['nc', 'scp', 'sftp', 'ftp'],
        console_options: { server: 'test1', port: 4001 },
        resources: ['test2-console'],
      },
    }),
    ubuntuVm(3, unixBed(4) + {
      labs: ['unix'],
      host+: { docker_priority: 10 },
    }),
  ],
  links: [
    {
      endpoints: [
        { host: 'test1', interface: 'eth2' },
        { host: 'test2', interface: 'eth2' },
      ],
      protocol: 'udp',
    },
  ],
}
