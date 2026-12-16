#!/usr/bin/python3
"""Fixed-operation root helper. No browser-supplied commands or configuration.

Only two owned namespaces are mutated. The VM's real NICs are read-only.
Installer binds execution to this VM's machine-id AND nova-academy hostname.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import time
import uuid

ROOT = Path('/var/lib/nerd-nova')
MARKER = Path('/etc/nerd-nova/target.json')
NAMES = ('nn-academy', 'nn-peer')
MISSIONS = ('rhel-link', 'route', 'arp', 'config-hosts')
HOSTS_DIR = Path('/etc/netns/nn-academy')
IP = '/usr/sbin/ip'
if not Path(IP).exists():
    IP = '/sbin/ip'
STATE = ROOT / 'attempt.json'
TTL = 45 * 60


def run(*args, ok=False, timeout=10):
    result = subprocess.run(list(args), capture_output=True, text=True,
                            timeout=timeout, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'})
    if result.returncode and not ok:
        raise RuntimeError('A lab operation failed; use Reset lab. No host NIC was changed.')
    return result


def ip(*args, **kwargs):
    return run(IP, *args, **kwargs)


def read_state():
    if not STATE.exists():
        return None
    if STATE.is_symlink():
        raise RuntimeError('Unsafe state file; reinstall the lab controller.')
    return json.loads(STATE.read_text())


def save_state(data):
    temp = ROOT / 'attempt.new'
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as file:
        json.dump(data, file, sort_keys=True)
        file.flush()
        os.fsync(file.fileno())
    os.replace(str(temp), str(STATE))


def namespace_names():
    return [line.split()[0] for line in ip('netns', 'list').stdout.splitlines() if line.strip()]


def protected_state():
    """Exclude lease countdowns; compare the protected addresses and routes."""
    interfaces = []
    for name in ('enp0s3', 'enp0s8'):
        result = ip('-j', 'address', 'show', 'dev', name, ok=True)
        if result.returncode:
            interfaces.append({'name': name, 'absent': True})
            continue
        for item in json.loads(result.stdout):
            interfaces.append({'name': name, 'mac': item.get('address'),
                               'up': 'UP' in item.get('flags', []),
                               'addresses': sorted((v.get('family'), v.get('local'), v.get('prefixlen'))
                                                   for v in item.get('addr_info', []))})
    routes = []
    for route in json.loads(ip('-j', 'route', 'show', 'table', 'all').stdout):
        if route.get('dev') in ('enp0s3', 'enp0s8'):
            routes.append({key: route.get(key) for key in ('dst', 'gateway', 'dev', 'table', 'metric', 'scope', 'type')})
    return {'interfaces': interfaces, 'routes': sorted(routes, key=lambda v: json.dumps(v, sort_keys=True))}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def guard():
    if os.geteuid() != 0:
        raise RuntimeError('The root-owned controller must be invoked through its installed sudo rule.')
    for path in (MARKER.parent, MARKER, ROOT):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError('Unsafe controller ownership or permissions.')
    marker = json.loads(MARKER.read_text())
    machine = Path('/etc/machine-id').read_text().strip()
    if socket.gethostname().split('.')[0] != 'nova-academy' or marker.get('machine_id') != machine:
        raise RuntimeError('Wrong VM. Only the enrolled nova-academy Vehicle Node is authorized.')


def status():
    data = read_state()
    active = bool(data and data.get('active'))
    return {'installed': True, 'version': 1, 'target': 'nova-academy',
            'mission': data.get('mission') if active else None, 'missions': list(MISSIONS), 'active': active,
            'attempt': data.get('id') if active else None,
            'expiresAt': data.get('expires') if active else None,
            'verified': bool(active and data.get('verified'))}


def reset(reason='operator-reset'):
    data = read_state()
    if not data or not data.get('active'):
        return {'reset': True, 'active': False, 'reason': 'already-clean'}
    # Ownership was recorded before creation. Never delete an unowned namespace.
    if data.get('owned') != list(NAMES):
        raise RuntimeError('Namespace ownership record is missing; refusing cleanup.')
    existing = namespace_names()
    for name in NAMES:
        if name in existing:
            # Do not kill terminals or other user processes. Deleting the name
            # disconnects it from future missions; the kernel reaps it on exit.
            ip('netns', 'delete', name)
    if data.get('mission') == 'config-hosts':
        hosts = HOSTS_DIR / 'hosts'
        if hosts.exists() and not hosts.is_symlink():
            hosts.unlink()
        if HOSTS_DIR.is_dir() and not HOSTS_DIR.is_symlink():
            for entry in HOSTS_DIR.iterdir():
                if entry.name == 'hosts.bak' and entry.is_file() and not entry.is_symlink():
                    entry.unlink()
            if not list(HOSTS_DIR.iterdir()):
                HOSTS_DIR.rmdir()
    data.update(active=False, reset_at=time.time(), reset_reason=reason)
    save_state(data)
    return {'reset': True, 'active': False, 'reason': reason,
            'protectedUnchanged': digest(protected_state()) == data['protected_hash']}


def deploy(mission='rhel-link'):
    if mission not in MISSIONS:
        raise RuntimeError('Mission is not authorized on the Vehicle Node.')
    data = read_state()
    if data and data.get('active'):
        if data.get('expires', 0) <= time.time():
            reset('expired')
        elif data.get('mission') == mission:
            return dict(status(), deployed=True, resumed=True)
        else:
            raise RuntimeError('Another mission is deployed. Reset that isolated attempt first.')
    existing = namespace_names()
    if any(name in existing for name in NAMES):
        raise RuntimeError('A reserved namespace already exists without ownership. No changes made.')
    for name in ('nn-a', 'nn-b'):
        if ip('link', 'show', name, ok=True).returncode == 0:
            raise RuntimeError('A reserved temporary interface already exists. No changes made.')
    data = {'id': str(uuid.uuid4()), 'mission': mission, 'active': True,
            'owned': list(NAMES), 'created': time.time(), 'expires': time.time() + TTL,
            'protected_hash': digest(protected_state()), 'verified': False}
    save_state(data)
    try:
        for name in NAMES:
            ip('netns', 'add', name)
        ip('link', 'add', 'nn-a', 'type', 'veth', 'peer', 'name', 'nn-b')
        ip('link', 'set', 'nn-a', 'netns', NAMES[0])
        ip('link', 'set', 'nn-b', 'netns', NAMES[1])
        for ns, old in zip(NAMES, ('nn-a', 'nn-b')):
            ip('-n', ns, 'link', 'set', old, 'name', 'lab0')
            ip('-n', ns, 'link', 'set', 'lo', 'up')
        ip('-n', NAMES[0], 'address', 'add', '192.0.2.10/30', 'dev', 'lab0')
        ip('-n', NAMES[1], 'address', 'add', '192.0.2.9/30', 'dev', 'lab0')
        ip('-n', NAMES[1], 'link', 'set', 'lab0', 'up')
        ip('-n', NAMES[0], 'link', 'set', 'lab0', 'up')
        if ip('netns', 'exec', NAMES[0], '/usr/bin/ping', '-c', '1', '-W', '2', '192.0.2.9', ok=True).returncode:
            raise RuntimeError('The healthy baseline failed its connectivity test. Deployment cancelled.')
        if mission == 'rhel-link':
            ip('-n', NAMES[0], 'link', 'set', 'lab0', 'down')
        elif mission == 'route':
            # Actual namespace routing: valid local gateway; deliberately incorrect shore next hop.
            ip('-n', NAMES[0], 'addr', 'add', '198.51.100.10/24', 'dev', 'lab0')
            ip('-n', NAMES[1], 'addr', 'add', '198.51.100.1/24', 'dev', 'lab0')
            ip('-n', NAMES[1], 'addr', 'add', '203.0.113.20/32', 'dev', 'lo')
            ip('-n', NAMES[0], 'route', 'add', '203.0.113.0/24',
               'via', '198.51.100.254', 'dev', 'lab0', 'onlink')
        elif mission == 'arp':
            # Real kernel neighbor entry causes actual L2 peer loss until replaced.
            ip('-n', NAMES[0], 'neigh', 'replace', '192.0.2.9',
               'lladdr', '02:aa:10:42:00:fe', 'dev', 'lab0', 'nud', 'permanent')
        elif mission == 'config-hosts':
            # ip netns exec bind-mounts only the reserved namespace's hosts file.
            if HOSTS_DIR.exists():
                raise RuntimeError('An existing namespace hosts directory requires review before deployment.')
            HOSTS_DIR.mkdir(mode=0o755)
            (HOSTS_DIR / 'hosts').write_text(
                '127.0.0.1 localhost\\n::1 localhost\\n192.0.2.99 relay.rapscallion.test relay\\n')
            ip('-n', NAMES[1], 'addr', 'add', '192.0.2.42/32', 'dev', 'lo')
            ip('-n', NAMES[0], 'route', 'add', '192.0.2.42/32',
               'via', '192.0.2.9', 'dev', 'lab0')
        if digest(protected_state()) != data['protected_hash']:
            raise RuntimeError('Protected networking changed during deployment. Deployment cancelled.')
        return dict(status(), deployed=True, resumed=False)
    except Exception:
        reset('deployment-failed')
        # A failed move can leave only these freshly-created temporary veths.
        for name in ('nn-a', 'nn-b'):
            if ip('link', 'show', name, ok=True).returncode == 0:
                ip('link', 'delete', name, ok=True)
        raise


def verify(mission='rhel-link'):
    if mission not in MISSIONS:
        raise RuntimeError('Mission is not authorized.')
    data = read_state()
    if not data or not data.get('active'):
        raise RuntimeError('No deployed mission. Deploy before verifying.')
    if data.get('mission') != mission:
        raise RuntimeError('Requested mission does not match deployed attempt.')
    if data['expires'] <= time.time():
        reset('expired')
        raise RuntimeError('The 45-minute lab lease expired and was cleaned up. Deploy a fresh attempt.')
    unchanged = digest(protected_state()) == data['protected_hash']
    if mission == 'rhel-link':
        link = ip('-n', NAMES[0], '-j', 'address', 'show', 'dev', 'lab0', ok=True)
        address = json.loads(link.stdout) if link.returncode == 0 else []
        up = bool(address and 'UP' in address[0].get('flags', []))
        expected = bool(address and any(v.get('local') == '192.0.2.10' and v.get('prefixlen') == 30
                                       for v in address[0].get('addr_info', [])))
        reachable = bool(up and ip('netns', 'exec', NAMES[0], '/usr/bin/ping', '-c', '3', '-W', '1',
                                  '192.0.2.9', ok=True).returncode == 0)
        routes = ip('-n', NAMES[0], '-j', 'route', 'show', ok=True)
        route_ok = bool(routes.returncode == 0 and any(v.get('dst') == '192.0.2.8/30' and v.get('dev') == 'lab0'
                                                       for v in json.loads(routes.stdout)))
        checks = {'linkUp': up, 'addressCorrect': expected, 'routePresent': route_ok,
                  'peerReachable': reachable, 'protectedUnchanged': unchanged}
    elif mission == 'route':
        routes = ip('-n', NAMES[0], '-j', 'route', 'show', ok=True)
        entries = json.loads(routes.stdout) if routes.returncode == 0 else []
        correct = any(v.get('dst') == '203.0.113.0/24' and
                      v.get('gateway') == '198.51.100.1' and v.get('dev') == 'lab0'
                      for v in entries)
        local = ip('netns', 'exec', NAMES[0], '/usr/bin/ping', '-c', '2', '-W', '1',
                   '198.51.100.1', ok=True).returncode == 0
        remote = correct and ip('netns', 'exec', NAMES[0], '/usr/bin/ping', '-c', '3',
                                '-W', '1', '203.0.113.20', ok=True).returncode == 0
        default_unchanged = not any(v.get('dst') == 'default' for v in entries)
        checks = {'localGateway': local, 'specificRoute': correct,
                  'remoteReachable': remote, 'defaultPreserved': default_unchanged,
                  'protectedUnchanged': unchanged}
    elif mission == 'arp':
        peer_mac = ip('-n', NAMES[1], '-j', 'link', 'show', 'dev', 'lab0')
        mac = json.loads(peer_mac.stdout)[0]['address'].lower()
        ping_ok = ip('netns', 'exec', NAMES[0], '/usr/bin/ping', '-c', '3',
                     '-W', '1', '192.0.2.9', ok=True).returncode == 0
        neighbor = ip('-n', NAMES[0], '-j', 'neigh', 'show', '192.0.2.9', 'dev', 'lab0', ok=True)
        entries = json.loads(neighbor.stdout) if neighbor.returncode == 0 else []
        learned = bool(entries and entries[0].get('lladdr', '').lower() == mac and
                       entries[0].get('state', '').upper() != 'PERMANENT')
        checks = {'peerReachable': ping_ok, 'neighborCorrect': learned,
                  'protectedUnchanged': unchanged}
    else:
        hosts = HOSTS_DIR / 'hosts'
        old = HOSTS_DIR / 'hosts.bak'
        safe = (hosts.is_file() and not hosts.is_symlink() and
                old.is_file() and not old.is_symlink())
        content = hosts.read_text() if safe else ''
        preserved = '127.0.0.1 localhost' in content and '::1 localhost' in content
        correct = any(line.split()[:2] == ['192.0.2.42', 'relay.rapscallion.test']
                      for line in content.splitlines() if not line.startswith('#'))
        original = old.read_text() if safe else ''
        backup = '192.0.2.99 relay.rapscallion.test' in original
        lookup = run(IP, 'netns', 'exec', NAMES[0], '/usr/bin/getent', 'hosts',
                     'relay.rapscallion.test', ok=True)
        resolved = lookup.returncode == 0 and '192.0.2.42' in lookup.stdout
        reachable = resolved and ip('netns', 'exec', NAMES[0], '/usr/bin/ping',
                                    '-c', '3', '-W', '1', 'relay.rapscallion.test',
                                    ok=True).returncode == 0
        checks = {'backupPreserved': backup, 'hostsMapping': correct,
                  'localhostPreserved': preserved, 'nameResolved': resolved,
                  'peerReachable': reachable, 'protectedUnchanged': unchanged}
    passed = all(checks.values())
    evidence = {'attempt': data['id'], 'checks': checks, 'at': time.time(), 'target': 'nova-academy'}
    data.update(verified=passed, evidence=evidence)
    save_state(data)
    return {'verified': passed, 'active': True, 'mission': mission, 'attempt': data['id'],
            'target': 'nova-academy', 'checks': checks, 'evidence': evidence,
            'receipt': digest(evidence)}


def main():
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in ('status', 'deploy', 'verify', 'reset', 'recover'):
        raise RuntimeError('Unknown operation.')
    action = sys.argv[1]
    if action in ('status', 'recover') and len(sys.argv) != 2:
        raise RuntimeError('Unexpected mission argument.')
    mission = sys.argv[2] if len(sys.argv) == 3 else 'rhel-link'
    if mission not in MISSIONS:
        raise RuntimeError('Mission not authorized.')
    guard()
    with (ROOT / 'controller.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == 'recover':
            data = read_state()
            result = reset('lease-expired') if data and data.get('active') and data.get('expires', 0) <= time.time() else {'recovered': False}
        elif action == 'status':
            result = status()
        elif action == 'deploy':
            result = deploy(mission)
        elif action == 'verify':
            result = verify(mission)
        else:
            data = read_state()
            if data and data.get('active') and data.get('mission') != mission:
                raise RuntimeError('Cannot reset a different deployed mission.')
            result = reset()
        print(json.dumps(result, separators=(',', ':')))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'error': str(error), 'verified': False}, separators=(',', ':')))
        sys.exit(1)
