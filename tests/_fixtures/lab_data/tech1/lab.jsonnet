// tech1: otto's own lab bed, the cell every bed lane leases (the Makefile's LAB_FILE).
//
// The four Ubuntu VMs come from one function, ubuntuVm(n): VM testN answers
// at 10.10.200.(10+N) and its eth2 data port at 192.168.1.(10+N), with the
// facts every VM shares. What one VM has and the others lack is its `extra`
// object, merged over the shared shape with `+`. The Zephyr instances, the
// BusyBox guests and the chaos guest are written out as they are: each is
// one of a kind.
//
// tests/_fixtures/goldens/tech1_lab.json is this file rendered, frozen
// (tests/unit/labs/test_testbed_templates.py holds the two equal).

local creds = [
  { login: 'vagrant', password: 'vagrant' },
  { login: 'test', password: 'Password1' },
];

// The account every Ubuntu VM has with no password and no key (scripts/bed/provision/base.sh). A
// login name alone declares a login by ssh key or agent, which its server refuses. The chaos
// guest has none.
local refusedKeyLogin = { login: 'nocred' };

// Element test<n>: one Ubuntu VM. Its host entry is the hidden `host` field,
// so an `extra` reaches it with `host+:`; `labs` and the element's own
// fields are set by `extra` directly.
local ubuntuVm(n, extra={}) = {
  name: 'test%d' % n,
  host:: {
    ip: '10.10.200.%d' % (10 + n),
    os_type: 'unix',
    valid_terms: ['ssh', 'telnet'],
    valid_transfers: ['scp', 'sftp', 'ftp', 'nc'],
    is_virtual: true,
    netem_capable: true,
    creds: creds + [refusedKeyLogin],
    interfaces: {
      eth2: { ip: '192.168.1.%d' % (10 + n), subnet: '192.168.1.0/24' },
    },
  },
  hosts: [self.host],
} + extra;

// The `mysql` service account on the unix regression VMs: no one logs in as
// it, so it is reached from `vagrant` through `sudo-su-shell`, the proxy the
// shared tests/custom_hosts module registers (every loader of this lab
// imports it). Appended after the VMs' own creds, so the login stays the first.
local mysqlProxy = { login: 'mysql', password: 'Password1', proxy: 'sudo-su-shell', via: 'vagrant' };

// The unix regression VMs' place in the rack, their docker parent role and
// their proxy user.
local unixBed(shelf) = {
  host+: {
    site: 'lab-a',
    rack: 1,
    shelf: shelf,
    docker_capable: true,
    creds+: [mysqlProxy],
  },
};

// The 5.15 i386 guest kernels were built without CONFIG_COMPAT_32BIT_TIME, and
// their userland is BusyBox 1.21.1, which sleeps only through the system calls
// that option provides. `sleep` returns at once there, so that BusyBox's
// `timeout -t`, which counts seconds by sleeping, ends its command in
// milliseconds. The lab says so, and otto starts its netcat listener there
// without `timeout`.
local noTimeout = { timeout_style: 'absent' };

// The old-kernel kmodcov guests behind test1 (docs/architecture/subsystems/kmodcov-guests.md):
// one QEMU guest per kernel, each on its own /30 through TAP kgeth-<n> on test1
// (test1's side first). The five 2.6 guests sit in 203.0.113.64/27; the newer
// guests, each base then its kernel-gcov twin, in 203.0.113.128/26; each
// guest's plain build (versioned symbols, no debug options) in 203.0.113.192/26,
// listed after its base and twin. Each guest reads coverage with the gcov
// wrapper of the column its modules build in. The TAPs are not declared as lab
// links yet: links serve impairment, which these guests do not need yet. The Vagrantfile's kmodcov-guests provisioner carries
// the same table, and tests/unit/host/test_kmodcov_guest_lab_entries.py holds
// the two equal.
local kmodcovGuests = [
  { id: 'kg2616-64', hop_ip: '203.0.113.65', ip: '203.0.113.66', tap: 'kgeth-1', port: 2460, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2616-64-plain', hop_ip: '203.0.113.193', ip: '203.0.113.194', tap: 'kgeth-18', port: 2477, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2616-32', hop_ip: '203.0.113.69', ip: '203.0.113.70', tap: 'kgeth-2', port: 2461, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2616-32-plain', hop_ip: '203.0.113.197', ip: '203.0.113.198', tap: 'kgeth-19', port: 2478, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2625-64', hop_ip: '203.0.113.73', ip: '203.0.113.74', tap: 'kgeth-3', port: 2462, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2625-64-plain', hop_ip: '203.0.113.201', ip: '203.0.113.202', tap: 'kgeth-20', port: 2479, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2625-32', hop_ip: '203.0.113.77', ip: '203.0.113.78', tap: 'kgeth-4', port: 2463, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2625-32-plain', hop_ip: '203.0.113.205', ip: '203.0.113.206', tap: 'kgeth-21', port: 2480, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2632-64', hop_ip: '203.0.113.81', ip: '203.0.113.82', tap: 'kgeth-5', port: 2464, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg2632-64-plain', hop_ip: '203.0.113.209', ip: '203.0.113.210', tap: 'kgeth-22', port: 2481, gcov: 'gcov-4.7-wrapper' },
  { id: 'kg313-64', hop_ip: '203.0.113.129', ip: '203.0.113.130', tap: 'kgeth-6', port: 2465, gcov: 'gcov-4.8-wrapper' },
  { id: 'kg313-64-gcov', hop_ip: '203.0.113.133', ip: '203.0.113.134', tap: 'kgeth-7', port: 2466, gcov: 'gcov-4.8-wrapper' },
  { id: 'kg313-64-plain', hop_ip: '203.0.113.213', ip: '203.0.113.214', tap: 'kgeth-23', port: 2482, gcov: 'gcov-4.8-wrapper' },
  { id: 'kg44-64', hop_ip: '203.0.113.137', ip: '203.0.113.138', tap: 'kgeth-8', port: 2467, gcov: 'gcov-5-wrapper' },
  { id: 'kg44-64-gcov', hop_ip: '203.0.113.141', ip: '203.0.113.142', tap: 'kgeth-9', port: 2468, gcov: 'gcov-5-wrapper' },
  { id: 'kg44-64-plain', hop_ip: '203.0.113.217', ip: '203.0.113.218', tap: 'kgeth-24', port: 2483, gcov: 'gcov-5-wrapper' },
  { id: 'kg54-64', hop_ip: '203.0.113.145', ip: '203.0.113.146', tap: 'kgeth-10', port: 2469, gcov: 'gcov-9-wrapper' },
  { id: 'kg54-64-gcov', hop_ip: '203.0.113.149', ip: '203.0.113.150', tap: 'kgeth-11', port: 2470, gcov: 'gcov-9-wrapper' },
  { id: 'kg54-64-plain', hop_ip: '203.0.113.221', ip: '203.0.113.222', tap: 'kgeth-25', port: 2484, gcov: 'gcov-9-wrapper' },
  { id: 'kg515-64', hop_ip: '203.0.113.153', ip: '203.0.113.154', tap: 'kgeth-12', port: 2471, gcov: 'gcov-11-wrapper' },
  { id: 'kg515-64-gcov', hop_ip: '203.0.113.157', ip: '203.0.113.158', tap: 'kgeth-13', port: 2472, gcov: 'gcov-11-wrapper' },
  { id: 'kg515-64-plain', hop_ip: '203.0.113.225', ip: '203.0.113.226', tap: 'kgeth-26', port: 2485, gcov: 'gcov-11-wrapper' },
  { id: 'kg515-32', hop_ip: '203.0.113.161', ip: '203.0.113.162', tap: 'kgeth-14', port: 2473, gcov: 'gcov-11-wrapper', userland_options: noTimeout },
  { id: 'kg515-32-gcov', hop_ip: '203.0.113.165', ip: '203.0.113.166', tap: 'kgeth-15', port: 2474, gcov: 'gcov-11-wrapper', userland_options: noTimeout },
  { id: 'kg515-32-plain', hop_ip: '203.0.113.229', ip: '203.0.113.230', tap: 'kgeth-27', port: 2486, gcov: 'gcov-11-wrapper', userland_options: noTimeout },
  { id: 'kg617-64', hop_ip: '203.0.113.169', ip: '203.0.113.170', tap: 'kgeth-16', port: 2475, gcov: 'gcov-15-wrapper' },
  { id: 'kg617-64-gcov', hop_ip: '203.0.113.173', ip: '203.0.113.174', tap: 'kgeth-17', port: 2476, gcov: 'gcov-15-wrapper' },
  { id: 'kg617-64-plain', hop_ip: '203.0.113.233', ip: '203.0.113.234', tap: 'kgeth-28', port: 2487, gcov: 'gcov-15-wrapper' },
];

local kmodcovSubnet(g) =
  local o = std.split(g.hop_ip, '.');
  '%s.%s.%s.%d/30' % [o[0], o[1], o[2], std.parseInt(o[3]) - 1];

// The guests are booted on demand, never by default; `kmodcov` is their own lab.
// dropbear 2012.55, the sshd of bb1350 and of every kernel guest, signs its host
// key with SHA-1 only, which asyncssh offers a host only by name.
local dropbear2012 = { server_host_key_algs: ['ssh-rsa'] };

local kmodcovElement(g) = {
  name: g.id,
  labs: ['kmodcov'],
  hosts: [
    {
      ip: g.ip,
      os_type: 'busybox',
      board: 'qemu',
      valid_terms: ['telnet', 'ssh', 'console'],
      valid_transfers: ['shell', 'nc'],
      console_options: { server: 'test1', port: g.port, escapes_iac: false },
      ssh_options: dropbear2012,
      is_virtual: true,
      hop: 'test1',
      creds: [{ login: 'root', password: 'otto' }],
      toolchain: { gcov: '/home/vagrant/build/kmodcov-kernels/' + g.gcov },
      [if std.objectHas(g, 'userland_options') then 'userland_options']: g.userland_options,
      // The guests' BusyBox, stated wherever its options are.
      [if std.objectHas(g, 'userland_options') then 'sw_version']: '1.21.1',
      interfaces: {
        eth0: { ip: g.ip, subnet: kmodcovSubnet(g) },
      },
    },
  ],
};


local test1 = ubuntuVm(1, unixBed(3) + {
  labs: ['unix', 'busybox', 'kmodcov', 'modules'],
  resources: ['test1-chassis'],
  metadata: { role: 'hub' },
  host+: {
    interfaces+: {
      'bbeth-1350': { ip: '198.51.100.18', subnet: '198.51.100.16/30' },
    },
  },
});

local test2 = ubuntuVm(2, unixBed(3) + {
  labs: ['unix', 'modules'],
  host+: {
    valid_terms: ['telnet', 'ssh', 'console'],
    valid_transfers: ['nc', 'scp', 'sftp', 'ftp'],
    console_options: { server: 'test1', port: 4001 },
    resources: ['test2-console'],
  },
});

local test3 = ubuntuVm(3, unixBed(4) + {
  labs: ['unix'],
  host+: { docker_priority: 10 },
});

// test4 is the hop of every Zephyr instance and of the chaos guest.
local test4 = ubuntuVm(4, {
  labs: ['embedded', 'chaos'],
  host+: {
    interfaces+: {
      'ubeth-data': { ip: '203.0.113.6', subnet: '203.0.113.4/30' },
    },
  },
});

// The kernel-module guests: one Ubuntu 24.04 QEMU guest behind test1 and one behind test2, where a
// runner loads modules without touching test1 and test2. The local bed has none yet, so the lab
// that holds them is `requested_only`: a run that names no view never holds, probes or reaps
// them. Each sits on a /30 of its own (203.0.113.8/30 and .12/30), guest side first.
// GUESTS in scripts/render_chaos_guest_seed.py is the source of truth for these literals
// (tests/unit/host/test_module_guest_lab_entries.py holds the two equal).
local moduleGuest(n) =
  local subnet = 4 * (n + 1);
  {
    name: 'ubumod%d' % n,
    labs: ['modules'],
    hosts: [
      {
        ip: '203.0.113.%d' % (subnet + 1),
        os_type: 'unix',
        board: 'qemu',
        os_name: 'ubuntu',
        os_version: '24.04',
        valid_terms: ['ssh'],
        valid_transfers: ['scp', 'sftp', 'nc'],
        is_virtual: true,
        hop: 'test%d' % n,
        creds: creds,
        interfaces: {
          eth1: { ip: '203.0.113.%d' % (subnet + 1), subnet: '203.0.113.%d/30' % subnet },
        },
      },
    ],
  };

{
  labs: {
    unix: {
      resources: ['test1', 'test2', 'test3'],
      metadata: { description: 'unix regression bed' },
    },
    busybox: {
      resources: ['test1', 'bb1161', 'bb1211', 'bb1281', 'bb1310', 'bb1350'],
    },
    embedded: {
      resources: [
        'test4',
        'zephyr37_fat',
        'zephyr37_lfs',
        'zephyr37_nofs',
        'zephyr27_fat',
        'zephyr44_lfs',
        'zephyr37_llext',
        'zephyr44_llext',
      ],
    },
    chaos: {
      resources: ['test4', 'ubu2404'],
      metadata: { description: 'reboot chaos: test4 and its QEMU Ubuntu guest' },
    },
    kmodcov: {
      resources: ['test1'] + [g.id for g in kmodcovGuests],
      metadata: { description: 'old-kernel kmodcov guests behind test1' },
    },
    modules: {
      resources: ['test1', 'test2', 'ubumod1', 'ubumod2'],
      metadata: {
        description: 'kernel-module guests behind test1 and test2, which only a runner has',
        requested_only: true,
      },
    },
  },
  elements: [
    test1,
    test2,
    test3,
    test4,
    {
      name: 'zephyr37_fat',
      labs: ['embedded'],
      hosts: [
        {
          ip: '192.0.2.1',
          os_type: 'zephyr',
          os_version: '3.7',
          valid_transfers: ['console'],
          filesystem: 'fat-ram',
          max_filename_len: 32,
          is_virtual: true,
          hop: 'test4',
          snmp: {
            address: test4.host.ip,
            port: 16101,
            community: 'public',
            oids: [
              '1.3.6.1.2.1.1.3.0',
              '1.3.6.1.4.1.63245.1.1.0',
              '1.3.6.1.4.1.63245.1.2.0',
              '1.3.6.1.4.1.63245.1.3.0',
              '1.3.6.1.4.1.63245.1.4.0',
            ],
          },
        },
      ],
    },
    {
      name: 'zephyr37_lfs',
      labs: ['embedded'],
      hosts: [
        {
          ip: '192.0.2.5',
          os_type: 'zephyr',
          os_version: '3.7',
          valid_transfers: ['console'],
          filesystem: 'littlefs',
          max_filename_len: 32,
          is_virtual: true,
          hop: 'test4',
          snmp: {
            address: test4.host.ip,
            port: 16102,
            community: 'public',
            oids: [
              '1.3.6.1.2.1.1.3.0',
              '1.3.6.1.4.1.63245.1.1.0',
              '1.3.6.1.4.1.63245.1.2.0',
              '1.3.6.1.4.1.63245.1.3.0',
              '1.3.6.1.4.1.63245.1.4.0',
            ],
          },
        },
      ],
    },
    {
      name: 'zephyr37_nofs',
      labs: ['embedded'],
      hosts: [
        {
          ip: '192.0.2.37',
          os_type: 'zephyr',
          os_version: '3.7',
          command_frame: 'zephyr-serial',
          valid_transfers: ['console'],
          filesystem: 'none',
          max_filename_len: 32,
          is_virtual: true,
          valid_terms: ['console'],
          console_options: {
            server: 'test4',
            port: 2325,
            // This guest keeps Zephyr's default 64-byte receive buffer. Pieces of
            // 16 leave room for the few that arrive together after a short stall;
            // the loading guests have an 8 KB buffer.
            write_chunk_size: 16,
            write_chunk_delay: 0.015,
          },
          hop: 'test4',
        },
      ],
    },
    {
      name: 'zephyr27_fat',
      labs: ['embedded'],
      hosts: [
        {
          ip: '192.0.2.13',
          os_type: 'zephyr',
          os_version: '2.7',
          command_frame: 'zephyr-inline',
          valid_transfers: ['console'],
          filesystem: 'fat-ram',
          max_filename_len: 32,
          is_virtual: true,
          hop: 'test4',
        },
      ],
    },
    {
      name: 'zephyr44_lfs',
      labs: ['embedded'],
      hosts: [
        {
          ip: '192.0.2.29',
          os_type: 'zephyr',
          os_version: '4.4',
          valid_transfers: ['console'],
          filesystem: 'littlefs',
          max_filename_len: 32,
          is_virtual: true,
          hop: 'test4',
          snmp: {
            address: test4.host.ip,
            port: 16108,
            community: 'public',
            oids: [
              '1.3.6.1.2.1.1.3.0',
              '1.3.6.1.4.1.63245.1.1.0',
              '1.3.6.1.4.1.63245.1.2.0',
              '1.3.6.1.4.1.63245.1.3.0',
              '1.3.6.1.4.1.63245.1.4.0',
            ],
          },
        },
      ],
    },
    {
      name: 'zephyr37_llext',
      labs: ['embedded'],
      hosts: [
        {
          ip: '192.0.2.33',
          os_type: 'zephyr',
          os_version: '3.7',
          command_frame: 'zephyr-serial',
          valid_transfers: ['console'],
          filesystem: 'none',
          loader: 'llext-hex',
          max_filename_len: 32,
          is_virtual: true,
          valid_terms: ['console'],
          console_options: {
            server: 'test4',
            port: 2323,
            write_chunk_size: 64,
            write_chunk_delay: 0.015,
          },
          toolchain: {
            sysroot: '/home/vagrant/zephyr-sdk-0.16.8/arm-zephyr-eabi',
            gcov: 'bin/arm-zephyr-eabi-gcov',
          },
          hop: 'test4',
        },
      ],
    },
    {
      name: 'zephyr44_llext',
      labs: ['embedded'],
      hosts: [
        {
          ip: '192.0.2.34',
          os_type: 'zephyr',
          os_version: '4.4',
          command_frame: 'zephyr-serial',
          valid_transfers: ['console'],
          filesystem: 'none',
          loader: 'llext-hex',
          max_filename_len: 32,
          is_virtual: true,
          valid_terms: ['console'],
          console_options: {
            server: 'test4',
            port: 2324,
            write_chunk_size: 64,
            write_chunk_delay: 0.015,
          },
          toolchain: {
            sysroot: '/home/vagrant/zephyr-sdk-1.0.1/gnu/arm-zephyr-eabi',
            gcov: 'bin/arm-zephyr-eabi-gcov',
          },
          hop: 'test4',
        },
      ],
    },
    {
      name: 'ubu2404',
      labs: ['chaos'],
      hosts: [
        {
          _comment: 'The chaos reboot target: an Ubuntu 24.04 QEMU guest behind test4. CHAOS_GUEST in scripts/render_chaos_guest_seed.py is the source of truth for these literals.',
          ip: '203.0.113.1',
          os_type: 'unix',
          board: 'qemu',
          os_name: 'ubuntu',
          os_version: '24.04',
          valid_terms: ['ssh'],
          valid_transfers: ['scp', 'sftp', 'nc'],
          is_virtual: true,
          netem_capable: true,
          hop: 'test4',
          creds: creds,
          interfaces: {
            eth1: { ip: '203.0.113.1', subnet: '203.0.113.0/30' },
            eth2: { ip: '203.0.113.5', subnet: '203.0.113.4/30' },
          },
        },
      ],
    },
    {
      name: 'bb1161',
      labs: ['busybox'],
      hosts: [
        {
          ip: '198.51.100.1',
          os_type: 'unix',
          command_frame: 'ash',
          board: 'qemu',
          sw_version: '1.16.1',
          valid_terms: ['telnet'],
          valid_transfers: ['shell', 'nc'],
          is_virtual: true,
          hop: 'test1',
          creds: [{ login: 'root', password: 'otto' }],
          userland_options: {
            applet_base64: 'absent',
            applet_nc: 'present',
            applet_poweroff: 'present',
            applet_scp: 'absent',
            applet_shutdown: 'absent',
            applet_uudecode: 'present',
            applet_uuencode: 'present',
            base64_flag: 'absent',
            checksum: 'md5sum',
            elevation: 'su',
            stat_size: 'stat',
            timeout_style: 'dash-t',
          },
        },
      ],
    },
    {
      name: 'bb1211',
      labs: ['busybox'],
      hosts: [
        {
          ip: '198.51.100.5',
          os_type: 'unix',
          command_frame: 'ash',
          board: 'qemu',
          sw_version: '1.21.1',
          valid_terms: ['telnet'],
          valid_transfers: ['shell', 'nc'],
          is_virtual: true,
          hop: 'test1',
          creds: [{ login: 'root', password: 'otto' }],
          userland_options: {
            applet_base64: 'present',
            applet_nc: 'present',
            applet_poweroff: 'present',
            applet_scp: 'absent',
            applet_shutdown: 'absent',
            applet_uudecode: 'present',
            applet_uuencode: 'present',
            base64_flag: '-d',
            checksum: 'md5sum',
            elevation: 'su',
            stat_size: 'stat',
            timeout_style: 'dash-t',
          },
        },
      ],
    },
    {
      name: 'bb1281',
      labs: ['busybox'],
      hosts: [
        {
          ip: '198.51.100.9',
          os_type: 'unix',
          command_frame: 'ash',
          board: 'qemu',
          sw_version: '1.28.1',
          valid_terms: ['telnet'],
          valid_transfers: ['shell', 'nc'],
          is_virtual: true,
          hop: 'test1',
          creds: [{ login: 'root', password: 'otto' }],
          userland_options: {
            applet_base64: 'present',
            applet_nc: 'present',
            applet_poweroff: 'present',
            applet_scp: 'absent',
            applet_shutdown: 'absent',
            applet_uudecode: 'present',
            applet_uuencode: 'present',
            base64_flag: '-d',
            checksum: 'md5sum',
            elevation: 'su',
            stat_size: 'stat',
            timeout_style: 'dash-t',
          },
        },
      ],
    },
    {
      name: 'bb1310',
      labs: ['busybox'],
      hosts: [
        {
          ip: '198.51.100.13',
          os_type: 'unix',
          command_frame: 'ash',
          board: 'qemu',
          sw_version: '1.31.0',
          valid_terms: ['telnet'],
          valid_transfers: ['shell', 'nc'],
          is_virtual: true,
          hop: 'test1',
          creds: [{ login: 'root', password: 'otto' }],
          userland_options: {
            applet_base64: 'present',
            applet_nc: 'present',
            applet_poweroff: 'present',
            applet_scp: 'absent',
            applet_shutdown: 'absent',
            applet_uudecode: 'present',
            applet_uuencode: 'present',
            base64_flag: '-d',
            checksum: 'md5sum',
            elevation: 'su',
            stat_size: 'stat',
            timeout_style: 'coreutils',
          },
        },
      ],
    },
    {
      name: 'bb1350',
      labs: ['busybox'],
      hosts: [
        {
          ip: '198.51.100.17',
          os_type: 'busybox',
          board: 'qemu',
          sw_version: '1.35.0',
          valid_terms: ['telnet', 'ssh', 'console'],
          valid_transfers: ['shell', 'nc'],
          console_options: { server: 'test1', port: 2450, escapes_iac: false },
          ssh_options: dropbear2012,
          is_virtual: true,
          hop: 'test1',
          creds: [{ login: 'root', password: 'otto' }],
          userland_options: {
            applet_base64: 'present',
            applet_nc: 'present',
            applet_poweroff: 'present',
            applet_scp: 'absent',
            applet_shutdown: 'absent',
            applet_uudecode: 'present',
            applet_uuencode: 'present',
            base64_flag: '-d',
            checksum: 'md5sum',
            elevation: 'su',
            stat_size: 'stat',
            timeout_style: 'coreutils',
          },
          interfaces: {
            eth0: { ip: '198.51.100.17', subnet: '198.51.100.16/30' },
          },
        },
      ],
    },
  ] + [kmodcovElement(g) for g in kmodcovGuests] + [moduleGuest(n) for n in [1, 2]],
  links: [
    {
      endpoints: [
        { host: 'test1', interface: 'eth2' },
        { host: 'test2', interface: 'eth2' },
      ],
      protocol: 'udp',
    },
    {
      _comment: "The bb1350 guest's /30 to its TAP on test1 -- the ONLY wire the guest has.",
      endpoints: [
        { host: 'test1', interface: 'bbeth-1350' },
        { host: 'bb1350-qemu', interface: 'eth0' },
      ],
      protocol: 'tcp',
    },
    {
      _comment: "The chaos guest's data plane to its TAP on test4; eth1 (mgmt) is never impaired.",
      endpoints: [
        { host: 'test4', interface: 'ubeth-data' },
        { host: 'ubu2404-qemu', interface: 'eth2' },
      ],
      protocol: 'udp',
    },
  ],
}
