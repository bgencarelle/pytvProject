"""
sync_bed.py – for the tests: a main server of one's own to fetch from – a real
sshd on a port of its own, run as this user, whose only keys are those that
machines.sh (its folder instead of the system: PYTV_SYNC_TEST) let in; and a
folder of stand-ins for PATH, so nothing touches this machine's own ~/.ssh.
"""
import getpass
import os
import shutil
import socket
import subprocess
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Bed:
    def __init__(self, top: str, movies: str, repo: str = ROOT):
        self.top, self.repo = os.path.join(top, "main-server"), repo
        self.bin, self.calls, self.port = os.path.join(top, "bin"), os.path.join(top, "ssh-calls"), 0
        os.makedirs(self.top)
        os.makedirs(self.bin, exist_ok=True)
        with open(os.path.join(self.top, "pytv-web.service"), "w") as f:
            f.write(f"ExecStart={repo}/.venv/bin/python web_player.py --movies {movies} --build\n")
        # (-F none, known_hosts of its own; "down" there: no line; a login that runs machines.sh: here, as root would)
        self.stub("ssh", f'''echo "$*" >> {self.calls}
[ -e {top}/down ] && {{ echo "ssh: connect: no line" >&2; exit 255; }}
for last; do :; done
case "$last" in *machines.sh*) export PYTV_SYNC_TEST={self.top}; exec sh -c "$last" ;; esac
exec {shutil.which("ssh")} -F none -o UserKnownHostsFile={top}/known_hosts -o StrictHostKeyChecking=accept-new "$@"''')
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", os.path.join(self.top, "host")], check=True)
        with open(os.path.join(self.top, "sshd_config"), "w") as f:
            f.write(f"Port {self.port}\nListenAddress 127.0.0.1\nHostKey {self.top}/host\nPidFile none\nUsePAM no\nStrictModes no\n"
                    f"PasswordAuthentication no\nKbdInteractiveAuthentication no\nAuthorizedKeysFile {self.top}/home/.ssh/authorized_keys\n"
                    "Subsystem sftp internal-sftp\n")
        self.sshd = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", os.path.join(self.top, "sshd_config")],
                                     stderr=open(os.path.join(self.top, "sshd.log"), "w"))
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.port), 1).close()
                break
            except OSError:
                time.sleep(.1)
        self.user = getpass.getuser()

    def stub(self, name: str, text: str) -> None:
        fp = os.path.join(self.bin, name)
        with open(fp, "w") as f:
            f.write("#!/bin/sh\n" + text + "\n")
        os.chmod(fp, 0o755)

    def machines(self, *args, answers=""):
        r = subprocess.run(["bash", os.path.join(self.repo, "machines.sh"), *args], input=answers, capture_output=True, text=True,
                           env={**os.environ, "PYTV_SYNC_TEST": self.top}, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def keys(self) -> str:
        try:
            with open(os.path.join(self.top, "home", ".ssh", "authorized_keys")) as f:
                return f.read()
        except OSError:
            return ""

    def close(self) -> None:
        self.sshd.terminate()
        self.sshd.wait()
