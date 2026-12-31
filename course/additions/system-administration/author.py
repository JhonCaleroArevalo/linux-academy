"""Render the System Administration catalog fragment from its exercise source."""

import json
from pathlib import Path
import shlex

from academy.catalog import digest
from academy.pedagogy import reference_fingerprint


DIRECTORY = Path(__file__).resolve().parent
STAGE = "Enterprise Linux Labs"
ARTIFACT = "report.txt"
fragment = {
    "package": "linux-academy-catalog", "schema": 1, "core_version": 1,
    "version": "1:1.2.0~rc2-1", "units": [], "exercises": [], "reviews": [],
    "instructions": {}, "commands": {}, "topics": {}, "competencies": {},
    "teaching": {}, "rank_sets": {}, "pipelines": {}, "resources": [],
}


def unit(name, title):
    fragment["units"].append({"unit": name, "title": title, "stage": STAGE,
                              "theory": [], "examples": [], "syntax": "", "exercises": []})


def lab(slug, title, context, objective, contract, tools, theory, expected, reference, example,
        *, files=None, links=None, sources=(), area="log", mastery=False):
    key = "ops-" + slug
    slot = 386 + len(fragment["exercises"])
    evidence = f"/var/{area}/linux-academy-lab/system-administration/{key}"
    work = f"/srv/academy/work/{key}"
    files = files or {}
    bundle = {"path": evidence, "files": files, "links": links or {}, "id": key}
    command_name = tools.split(", ")[0] + " · " + slug.replace("-", " ")
    instructions = {
        "command": command_name, "task": objective,
        "sources": [f"{key}/input/{name}" for name in files],
        "hints": [
            theory.split(". ")[0] + ".",
            "Identify the relevant record or live observation described under Available Evidence.",
            "Use the matching Guided Example to check how the fields are selected and interpreted.",
            "Check each result line against the requested order and format. Save the report in the stated output path.",
        ],
    }
    card = {
        "title": title, "lesson": theory,
        "example": {"command": example, "explanation": "Practice the same interpretation with independent data."},
    }
    brief = {
        "context": context, "objective": objective, "known_label": "Available Evidence",
        "known": [*sources, *(f"Read-only case file — `{evidence}/{name}`." for name in files if not name.startswith("unit-tree/"))],
        "requirements": [contract, "End each report line with a newline."],
    }
    exercise = {
        "id": key, "title": ("Mastery Challenge · " if mastery else "") + title,
        "difficulty": "Advanced" if mastery else "Intermediate",
        "evaluation": {"position": slot, "difficulty": "Difficult" if mastery else "Normal",
                       "base_seconds": 450 if mastery else 300},
        "artifact": ARTIFACT, "native_input": evidence, "native_work": work,
        "native_inputs": [bundle] if files else [], "native_dependencies": [key],
        "task": objective, "brief": brief, "lessons": [card], "fixtures": files,
        "hints": instructions["hints"], "explanation": theory,
        "solution": "set -eo pipefail\n{\n" + reference.replace("@CASE@", evidence) + f'\n}} > "{work}/{ARTIFACT}"',
        "expected": expected + "\n",
    }
    if mastery:
        exercise["mastery"] = True
    command = {"theory": [theory], "syntax": "", "examples": []}
    exercise["content_revision"] = digest({
        "reference": reference_fingerprint(exercise), "brief": brief, "instruction": instructions,
        "teaching": card, "command": command, "evaluation": exercise["evaluation"],
    })
    fragment["units"][-1]["exercises"].append(exercise)
    fragment["exercises"].append(key)
    if files:
        fragment["resources"].append(evidence)
    fragment["instructions"][key] = instructions
    fragment["commands"][command_name] = command
    fragment["topics"][key] = tools.split(", ")
    skill = "admin." + slug
    fragment["competencies"][key] = {"required": [skill, "shell.stdout"], "optional": [], "practice_requires": []}
    fragment["teaching"][skill] = card | {"introduced": key, "prerequisites": ["shell.stdout"], "id": skill}


def capture(slug, title, context, objective, contract, tools, theory, data, expected, selector, practice,
            *, name="observation.txt", area="log", mastery=False, practice_selector=None):
    reading = f'awk {shlex.quote(selector)}'
    practice_reading = f'awk {shlex.quote(practice_selector)}' if practice_selector else reading
    example = f"printf '%s\\n' {shlex.quote(practice)} | {practice_reading}"
    sources = ("A read-only case record representing the system at the time of the observation.",)
    lab(slug, title, context, objective, contract, tools,
        theory + " The example uses awk conditions before braces to select rows. Fields are separated by whitespace unless -F or FS sets a delimiter. print writes selected fields separated by one space and ends the row with a newline.",
        expected, f'{reading} "@CASE@/{name}"', example, sources=sources,
        files={name: data + "\n"}, area=area, mastery=mastery)


unit("ops-platform", "Hardware and operating system")

capture("cpu-topology", "Plan one worker per online core", "A scheduling change needs a physical-core count.",
        "Count distinct online socket/core pairs in the supplied CPU topology.",
        "Write the count as one decimal integer.", "lscpu",
        "A logical CPU can share a physical core with a sibling thread. The same core ID can occur in different sockets. In a normalized CPU, socket, core, online export, a row marked yes contributes its socket/core pair. The associative array remembers pairs and END prints the total after all rows.",
        "CPU SOCKET CORE ONLINE\n0 0 0 yes\n1 0 0 yes\n2 0 1 no\n3 1 0 yes",
        "2", '$4=="yes" && !seen[$2,$3]++ {count++} END {print count+0}',
        "CPU SOCKET CORE ONLINE\n0 0 2 yes\n1 0 2 yes\n2 0 3 yes")

capture("cpu-entitlement", "Choose the worker pool size", "A worker under a CPU constraint is oversizing its pool.",
        "Report the available CPU count and whether it is below the installed count.",
        "Write the available count and restricted or full, with one separating space.", "nproc",
        "nproc reports processing units available to the calling process. nproc --all reports installed units. A pool should size itself from the available count. The comparison uses the available and installed columns, and the expression after ? selects the classification.",
        "AVAILABLE INSTALLED\n2 8", "2 restricted", 'NR==2 {print $1,($1<$2?"restricted":"full")}', "AVAILABLE INSTALLED\n4 4")

capture("memory-pressure", "Assess free memory and swap", "Support must decide whether low free RAM alone explains an alert.",
        "Report available RAM and swap in use from the supplied memory summary.",
        "Write two decimal KiB values in that order separated by one space.", "free, /proc/meminfo",
        "free -k reports KiB. The Mem available field estimates RAM usable for new work without swapping. It differs from the free field. The Swap used field reports occupied swap and can be zero. The supplied summary uses total, used, free, shared, buff/cache and available for Mem and total, used and free for Swap. The last Mem field is available; the third Swap field is used.",
        "total used free shared buff/cache available\nMem: 4096000 2800000 100000 12000 1196000 900000\nSwap: 1048576 131072 917504",
        "900000 131072", '$1=="Mem:" {ram=$7} $1=="Swap:" {print ram,$3}',
        "total used free shared buff/cache available\nMem: 1000 450 50 1 500 400\nSwap: 0 0 0")

capture("host-identity", "Identify the persistent host label", "Inventory and interactive prompts disagree about a server name.",
        "Identify the persistent host name in the recorded identity fields.",
        "Write the hostname alone.", "hostnamectl",
        "Static hostname is the configured persistent name. Transient hostname can come from network configuration and pretty hostname is a human-facing label. hostnamectl queries the manager when its system bus is accessible. The supplied record separates normalized field names from values with one equals sign.",
        "PrettyHostname=Payroll node\nTransientHostname=edge-temp\nStaticHostname=payroll-02",
        "payroll-02", 'BEGIN {FS="="} $1=="StaticHostname" {print $2}',
        "TransientHostname=temporary\nStaticHostname=inventory-04")

capture("uptime-load", "Read a load trend after boot", "An incident report compares recent and sustained load.",
        "Determine whether the one-minute load exceeds the fifteen-minute load.",
        "Write rising when the one-minute value is greater, or steady-or-falling otherwise.", "uptime, /proc/loadavg",
        "Load averages describe runnable and uninterruptible tasks over 1, 5 and 15 minutes. They are neither percentages nor interchangeable with CPU utilization. The saved record uses the first three fields of the procfs load report. The comparison after ? selects the report label.",
        "2.80 1.10 0.45 2/180 4210", "rising",
        '{print ($1>$3?"rising":"steady-or-falling")}', "0.10 0.22 0.80 1/48 75")

capture("page-size", "Select the page-aligned buffer", "An application setting requires a whole number of memory pages.",
        "Identify the candidate buffer size aligned to the recorded page size.",
        "Write the candidate byte count alone.", "getconf",
        "getconf PAGESIZE returns the system memory page size in bytes. A byte count is aligned if its remainder on division by the page size is zero. The first row contains the page size, each following row contains one candidate, and awk % computes the remainder.",
        "4096\n6000\n16384\n19000", "16384", 'NR==1 {page=$1;next} $1%page==0 {print $1}',
        "8192\n9000\n24576")

capture("time-locale-virt", "Reconcile deployment identity and display settings",
        "A deployment checklist needs a virtualization class, a timezone and the effective time locale.",
        "Report the three effective settings from the supplied deployment summary.",
        "Write virtualization ID, timezone and effective LC_TIME separated by single spaces.",
        "systemd-detect-virt, timedatectl, locale",
        "systemd-detect-virt identifies the virtualization technology or reports none. A timedatectl query reports the configured timezone and separate synchronization state. locale reports localization categories. A nonempty LC_ALL overrides LC_TIME. If both are unset, LANG supplies the fallback. The normalized report writes one settings value per row in the labeled order, using a dash for unset. The expression after ? chooses the first applicable locale.",
        "VIRT kvm\nZONE Europe/Paris\nLANG C.UTF-8\nLC_TIME fr_FR.UTF-8\nLC_ALL C",
        "kvm Europe/Paris C", '{v[$1]=$2} END {print v["VIRT"],v["ZONE"],(v["LC_ALL"]!="-"?v["LC_ALL"]:(v["LC_TIME"]!="-"?v["LC_TIME"]:v["LANG"]))}',
        "VIRT none\nZONE UTC\nLANG C\nLC_TIME C.UTF-8\nLC_ALL -", mastery=True)

unit("ops-storage", "Storage and filesystems")

capture("block-parent", "Identify a partition's backing disk", "A replacement ticket names a partition rather than the disk.",
        "Identify the parent disk and the partition's major:minor number for the row marked data.",
        "Write parent name and major:minor separated by one space.", "lsblk, /sys/block",
        "lsblk can report NAME, TYPE, PKNAME and MAJ:MIN explicitly. A partition's PKNAME identifies its parent device. A major:minor pair identifies a kernel device number. Sysfs /sys/block lists top-level devices, while /sys/dev/block indexes devices by number. The supplied normalized record adds a role column.",
        "NAME TYPE PKNAME MAJ:MIN ROLE\nvda disk - 252:0 system\nvdb disk - 252:16 storage\nvdb1 part vdb 252:17 data",
        "vdb 252:17", '$2=="part" && $5=="data" {print $3,$4}',
        "NAME TYPE PKNAME MAJ:MIN ROLE\nsda disk - 8:0 storage\nsda3 part sda 8:3 data")

capture("volume-admission", "Decide where an import fits", "A batch needs space for payload and an inode for each new file.",
        "Identify the only mount that can accept 20000 KiB and 120 new inodes.",
        "Write the mount path alone.", "df, df -i",
        "df -k reports block capacity in KiB and df -i reports inode capacity. Compare available blocks and free inode counts independently. Each normalized row joins the two readings by mount. In the example both comparisons must pass because && means logical AND.",
        "MOUNT AVAILABLE_KIB FREE_INODES\n/srv/archive 28000 55\n/srv/staging 19800 500\n/srv/import 24000 125",
        "/srv/import", 'NR>1 && $2>=20000 && $3>=120 {print $1}',
        "MOUNT AVAILABLE_KIB FREE_INODES\n/srv/hold 40000 4\n/srv/ready 35000 300")

lab("directory-allocation", "Find the largest directory allocation", "Operations needs a first candidate for storage cleanup.",
    "Identify which of alpha and beta occupies more allocated storage in the evidence tree.",
    "Write the directory basename alone.", "du",
    "du -sk summarizes a tree using allocated storage in 1024-byte units. Apparent file length can exceed allocated storage for sparse files. Hard links can make allocated-block attribution depend on operand order. These two ordinary evidence trees have no shared links. sort -nr orders by the numeric first column descending, and awk reads the first row and takes its last slash-separated component.",
    "beta", 'du -sk "@CASE@/alpha" "@CASE@/beta" | sort -nr | awk \'NR==1 {n=split($2,p,"/");print p[n]}\'',
    'du -sk /usr/share/doc/bash /usr/share/doc/dpkg | sort -nr | awk \'NR==1 {n=split($2,p,"/");print p[n]}\'',
    files={"alpha/note.txt": "small\n", "beta/transfer-index.txt": "delivery record\n" * 1300}, area="lib")

capture("mount-access", "Explain why writes fail on a mounted filesystem",
        "An application reports a read-only filesystem during an import.",
        "Identify the VFS access mode and whether program execution is disabled on the import mount.",
        "Write the exact access and execution flags in that order separated by one space.", "findmnt, /proc/self/mountinfo",
        "findmnt can show per-mount VFS-OPTIONS separately from FS-OPTIONS. A read-only flag and command execution policy describe distinct aspects of a mount. Options in the third column are comma-separated. awk split returns the number of pieces, and the loop records each exact option name.",
        "TARGET FSTYPE VFS-OPTIONS\n/srv/import ext4 ro,nosuid,nodev,noexec\n/srv/cache xfs rw,relatime",
        "ro noexec",
        '$1=="/srv/import" {n=split($3,a,",");for(i=1;i<=n;i++) f[a[i]]=1;print (f["ro"]?"ro":"rw"),(f["noexec"]?"noexec":"exec")}',
        "TARGET FSTYPE VFS-OPTIONS\n/srv/import ext4 rw,nodev,relatime")

capture("filesystem-properties", "Check a filename against a component limit",
        "A data feed may generate file names longer than the target permits.",
        "Identify the largest candidate component length that the target accepts.",
        "Write the length in bytes as a decimal integer.", "stat -f, getconf",
        "GNU stat -f reports filesystem properties. Its %l format prints the maximum filename component length, and %S means the fundamental block size. A component is one name between slashes. A filename limit here is measured in bytes. The first row holds the limit. For each later row, update the maximum if the length is within the limit and larger than the prior maximum.",
        "255\n120\n256\n249\n260", "249",
        'NR==1 {limit=$1;next} $1<=limit && $1>best {best=$1} END {print best}',
        "63\n64\n61\n40")

capture("mount-drift", "Compare persistent and active mount policy",
        "A maintenance change may have been saved without taking effect.",
        "Identify which mount has a different active read/write mode from its configured mode.",
        "Write mountpoint, configured mode and active mode separated by single spaces.", "findmnt, /etc/fstab",
        "An fstab entry declares persistent intent. Live mount information records current effective state. Compare readings by mountpoint because their orders may differ. This normalized evidence has source, mountpoint and mode columns. awk stores persistent mode by mountpoint and looks it up when processing the live record.",
        "FSTAB /srv/export ro\nFSTAB /srv/hold rw\nLIVE /srv/hold rw\nLIVE /srv/export rw",
        "/srv/export ro rw",
        '$1=="FSTAB" {mode[$2]=$3} $1=="LIVE" && $2 in mode && mode[$2]!=$3 {print $2,mode[$2],$3}',
        "FSTAB /srv/transfer rw\nLIVE /srv/transfer ro", mastery=True)


unit("ops-processes", "Processes, jobs and performance")

capture("process-tree", "Trace a worker to its service parent",
        "Operations must attribute a blocked helper to a supervising process.",
        "Find the direct parent of the waiting worker in the process inventory.",
        "Write the parent's PID and executable name separated by one space.", "ps, pgrep",
        "ps can display PID, PPID and comm for process attribution. PPID is the direct parent, not the process group or an arbitrary ancestor. pgrep can narrow live candidates by exact name and parent. The supplied rows introduce supervisors before workers. Store command names keyed by PID and look up the worker's PPID.",
        "PID PPID COMM STATE\n20 1 importer S\n35 20 stage-writer D\n41 1 runner S\n42 41 worker R",
        "20 importer", 'NR>1 {name[$1]=$3} $4=="D" {print $2,name[$2]}',
        "PID PPID COMM STATE\n61 1 manager S\n64 61 receiver D")

lab("owned-signal", "Stop only the selected maintenance helper",
    "Two disposable helper jobs share a maintenance shell. One must pause while the peer remains available.",
    "In one Bash session, start two disposable sleep jobs, stop only the first, and record the result.",
    "Write stopped peer-running when the first is stopped and the second is still running.",
    "kill, ps",
    "Start sleep with & and capture $! immediately to retain that authorized child PID. kill -STOP sends a stop signal to the selected PID. ps -p PID -o stat= prints process state without a heading. A leading T means stopped. kill -0 checks that a PID is signalable without delivering a signal. kill -CONT resumes a stopped process. For cleanup use TERM, resume the stopped child so it can exit, and wait for both children. Never signal unrelated jobs. The example rehearses this with one short-lived helper.",
    "stopped peer-running",
    'sleep 8 &\nfirst=$!\nsleep 8 &\npeer=$!\ntrap \'kill -TERM "$first" "$peer" 2>/dev/null || :; kill -CONT "$first" 2>/dev/null || :; wait "$first" "$peer" 2>/dev/null || :\' EXIT\nkill -STOP "$first"\n[[ $(ps -p "$first" -o stat=) == T* ]]\n[[ $(ps -p "$peer" -o stat=) == [RS]* ]]\nprintf "stopped peer-running\\n"',
    'sleep 3 & helper=$!; kill -STOP "$helper"; ps -p "$helper" -o stat=; kill -CONT "$helper"; wait "$helper"',
    sources=("Two harmless child processes created for this exercise in your own shell.",))

capture("signal-selection", "Select the safe termination scope",
        "An incident report contains same-named helpers from multiple parents.",
        "Identify the process that matches the recorded maintenance parent and exact helper name.",
        "Write the matching PID alone.", "pgrep, pkill",
        "pgrep lists candidate PIDs. pkill signals its matches and defaults to TERM. An exact name with -x plus a known parent with -P narrows a live match. Preview the matches and confirm the expected PID before signaling an authorized child. Names or a user ID alone can select unrelated processes. The captured parent is 620 and the authorized name is worker.",
        "PID PPID COMM\n631 620 worker\n632 620 worker-hook\n633 621 worker",
        "631", '$2==620 && $3=="worker" {print $1}',
        "PID PPID COMM\n728 620 worker\n729 621 worker")

capture("job-control", "Recover a stopped background job",
        "A support ticket asks which job can be resumed while retaining the prompt.",
        "Identify the stopped job and the job-control action that resumes it in the background.",
        "Write its job number without punctuation followed by bg, separated by one space.",
        "jobs, fg, bg",
        "jobs lists jobs belonging to the current interactive Bash. A job number is distinct from a PID. bg %N resumes a stopped job in the background. fg %N gives it the foreground terminal. In the normalized evidence the second field is the state, and the third field is the worker name.",
        "JOB STATE WORKER\n1 Running exporter\n2 Stopped importer\n3 Running notifier",
        "2 bg", '$2=="Stopped" {print $1,"bg"}',
        "JOB STATE WORKER\n4 Running collector\n7 Stopped updater")

capture("hangup-result", "Identify the hangup-resistant worker",
        "A session handover records which child was alive after a controlled SIGHUP test.",
        "Identify the child that was alive after SIGHUP.",
        "Write the worker name alone.", "nohup",
        "nohup starts a program with SIGHUP ignored. The & operator starts it in the background separately. The current service can still terminate its children when the Workspace ends. In the recorded results, match SIGHUP plus alive. A shell exit code alone is not a general proof of which signal was delivered.",
        "WORKER SIGNAL OUTCOME\ntransfer SIGHUP alive\ncleanup SIGHUP exited\nscanner SIGTERM exited",
        "transfer", '$2=="SIGHUP" && $3=="alive" {print $1}',
        "WORKER SIGNAL OUTCOME\narchive SIGHUP alive\nindexer SIGHUP exited")

lab("worker-niceness", "Lower the priority of one owned worker",
    "An optional maintenance child should yield more readily to interactive work.",
    "Increase the niceness of one disposable child by three and confirm the change.",
    "Write the observed increase as a decimal integer.", "nice, renice, ps",
    "A higher niceness typically lowers scheduling priority. An unprivileged owner can increase its child's numeric niceness without elevated privileges. nice -n requests a relative startup adjustment. renice --priority VALUE -p PID sets an absolute niceness. ps -o ni= selects the value without a heading, and Bash arithmetic evaluates the difference. Do not target another session's process.",
    "3",
    'sleep 8 &\nchild=$!\ntrap \'kill "$child" 2>/dev/null || :; wait "$child" 2>/dev/null || :\' EXIT\nbefore=$(ps -p "$child" -o ni=)\nrenice --priority "$((before+3))" -p "$child" >/dev/null\nafter=$(ps -p "$child" -o ni=)\nprintf "%d\\n" "$((after-before))"',
    'nice -n 2 /bin/bash -c \'ps -p "$$" -o ni=\'',
    sources=("One disposable child created by your own Workspace Bash.",))

capture("worker-limits", "Explain an open-file limit mismatch",
        "A descendant worker reports EMFILE earlier than its parent shell.",
        "Identify the process with the lowest soft open-file limit and its limit.",
        "Write worker name and soft limit separated by one space.", "ulimit, prlimit, /proc/self/limits",
        "A soft limit is enforced during normal operation. The hard limit normally caps how far an unprivileged process may raise the soft limit. ulimit -Sn reports the current shell's soft descriptor limit. prlimit --pid PID --nofile queries a selected process. The normalized rows contain process name, soft and hard values, in that order.",
        "PROCESS SOFT HARD\nlauncher 1024 4096\nextractor 128 4096\nreporter 512 512",
        "extractor 128", 'NR==2 || (NR>2 && $2<low) {name=$1;low=$2} END {print name,low}',
        "PROCESS SOFT HARD\nworker-a 64 128\nworker-b 80 512")

capture("performance-samples", "Distinguish CPU pressure from blocked I/O",
        "A dashboard shows a queue immediately after an import starts.",
        "Identify the interval whose blocked-task count is positive and whose I/O wait is at least 25 percent.",
        "Write the sample identifier alone.", "top, vmstat, pmap",
        "vmstat's first row after headers can summarize time since boot. Later rows report interval rates or instantaneous values according to field type. A blocked count and I/O wait together help prioritize investigation. top shows task and CPU samples, while pmap shows a selected process's virtual mappings and, in extended output, resident pages. In this normalized capture, skip the since-boot row and inspect blocked and I/O-wait columns.",
        "SAMPLE RUNNABLE BLOCKED WA_PERCENT\nboot 3 4 31\n09:10 11 0 2\n09:11 2 3 29\n09:12 1 1 5",
        "09:11", 'NR>1 && $1!="boot" && $3>0 && $4>=25 {print $1}',
        "SAMPLE RUNNABLE BLOCKED WA_PERCENT\nboot 1 7 39\n12:04 1 2 26", mastery=True)

unit("ops-networking", "Network administration")

capture("link-readiness", "Identify the link ready for a service",
        "An interface was brought administratively up, but the service still needs carrier and an address.",
        "Identify the one interface with administrative UP, carrier UP and an assigned IPv4 prefix.",
        "Write interface name and IPv4 prefix separated by one space.",
        "ip link, ip addr, /sys/class/net",
        "ip link shows link flags and operational state. Administrative UP and LOWER_UP describe separate facts. ip addr shows local addresses and prefix lengths. The supplied normalized inventory lists both link values plus IPv4, using a dash for no address.",
        "IFACE ADMIN CARRIER IPV4\nlan0 UP DOWN -\nlan1 UP UP 192.0.2.10/24\nlan2 DOWN DOWN 198.51.100.20/24",
        "lan1 192.0.2.10/24", '$2=="UP" && $3=="UP" && $4!="-" {print $1,$4}',
        "IFACE ADMIN CARRIER IPV4\nbackup0 UP DOWN -\nbackup1 UP UP 203.0.113.4/24")

capture("default-route", "Identify the preferred IPv4 default",
        "A handover lists multiple routes in the same main table.",
        "Identify the lowest-metric IPv4 default route in the supplied main-table inventory.",
        "Write interface, next-hop address and metric separated by single spaces.",
        "ip route, ip route get",
        "A default matches destinations with no more-specific route. Among the supplied eligible defaults, smaller metric wins. A live ip route get lookup shows a concrete kernel decision for a destination and can reflect policy rules. The normalized records order destination, next hop, device and metric. Track the smallest default metric seen.",
        "DEST VIA DEV METRIC\ndefault 192.0.2.1 net0 200\n192.0.2.0/24 - net0 0\ndefault 198.51.100.1 net1 50",
        "net1 198.51.100.1 50",
        '$1=="default" && (!found || $4<metric) {found=1;metric=$4;via=$2;dev=$3} END {print dev,via,metric}',
        "DEST VIA DEV METRIC\ndefault 203.0.113.1 en0 10\ndefault 192.0.2.1 en1 100")

capture("route-policy", "Trace a source policy to its table",
        "Traffic from one assigned source is routed according to a dedicated policy.",
        "Identify the first matching table for source 192.0.2.10.",
        "Write priority and table separated by one space.", "ip rule",
        "The policy database processes rules in ascending numerical priority. A source selector can target traffic from a specific address. This record is sorted by priority and includes only usable lookup tables for the example. Read the first matching source or all row, then awk exit stops scanning.",
        "PRIORITY SOURCE TABLE\n100 198.51.100.10 backup\n120 192.0.2.10 service\n32766 all main",
        "120 service", '$2=="192.0.2.10" || $2=="all" {print $1,$3;exit}',
        "PRIORITY SOURCE TABLE\n100 198.51.100.10 backup\n32766 all main")

capture("neighbor-state", "Identify a failed next-hop neighbor",
        "A route is installed, but packets never reach the next hop on the selected link.",
        "Identify the address whose neighbor resolution failed.",
        "Write address and interface separated by one space.", "ip neigh",
        "The neighbor table maps next-hop IP addresses to link-layer addresses. STALE is a cached entry that needs verification on use. FAILED means neighbor resolution did not succeed. The snapshot has address, interface and state columns. Checking this table does not change routes or require a probe.",
        "ADDR DEV STATE\n192.0.2.1 lan0 FAILED\n192.0.2.2 lan0 STALE\n192.0.2.3 lan0 REACHABLE",
        "192.0.2.1 lan0", '$3=="FAILED" {print $1,$2}',
        "ADDR DEV STATE\n198.51.100.1 lan2 STALE\n198.51.100.2 lan2 FAILED")

capture("traffic-deltas", "Calculate traffic during a capture interval",
        "A service handover needs the traffic added during its test window.",
        "Calculate the receive and transmit byte increases on the captured link.",
        "Write receive increase and transmit increase in bytes separated by one space.",
        "ip -s link, nstat",
        "ip -s link reports cumulative interface counters, and nstat reports protocol counters. They describe different layers. For nstat, -a requests absolute counters and -s prevents history updates. The case records two readings of the same unchanged interface with no reset or wrap. Subtract before from after independently for RX and TX.",
        "TIME RX_BYTES TX_BYTES\nbefore 1200 860\nafter 3200 1110",
        "2000 250", '$1=="before" {rx=$2;tx=$3} $1=="after" {print $2-rx,$3-tx}',
        "TIME RX_BYTES TX_BYTES\nbefore 100 80\nafter 140 95")

lab("unix-listener", "Find a local Unix listener",
    "An application exposes its control endpoint through a private Unix socket.",
    "Identify the socket type and listening state for the supplied disposable local endpoint.",
    "Write u_str LISTEN separated by one space if the endpoint matches both properties.",
    "ss",
    "ss -xln displays listening Unix sockets with numeric output and -H removes the heading. In this mode the first fields identify the socket type and state. A Unix stream listener has type u_str and state LISTEN, unlike an unconnected UDP endpoint. The case helper binds within a temporary directory and prints its socket filename once ready. The loop polls only the readiness file, and the trap ends the child and removes its temporary files.",
    "u_str LISTEN",
    """scratch=$(mktemp -d)
python3 "@CASE@/endpoint.py" "$scratch" > "$scratch/ready" &
child=$!
trap 'kill "$child" 2>/dev/null || :; wait "$child" 2>/dev/null || :; rm -r -- "$scratch"' EXIT
for ((i=0;i<40;i++)); do
    [[ -s "$scratch/ready" ]] && break
    sleep 0.05
done
endpoint=$(cat "$scratch/ready")
[[ -n "$endpoint" ]]
ss -H -xln | awk -v path="$endpoint" '$5==path {print $1,$2}'""",
    'ss -H -xln | awk \'$1=="u_str" && $2=="LISTEN" {print $1,$2}\'',
    files={"endpoint.py": """import pathlib
import socket
import sys
import time

path = str(pathlib.Path(sys.argv[1]) / "endpoint")
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
    listener.bind(path)
    listener.listen()
    print(path, flush=True)
    time.sleep(10)
"""})

capture("nss-local-result", "Attribute a local address lookup",
        "The service name returns a different address from its numeric DNS lookup.",
        "Identify the IPv4 address in the files-only lookup for the named endpoint.",
        "Write the IPv4 address alone.",
        "getent hosts, /etc/hosts",
        "getent hosts uses the configured NSS hosts database. getent -s files hosts NAME requests just the files source. The files query tells whether the static hosts database supplies the address. The capture labels the lookup source and lists the returned address and name. DNS is retained as separate evidence.",
        "SOURCE IP NAME\nfiles 192.0.2.14 inventory.academy.test\ndns 198.51.100.20 inventory.academy.test",
        "192.0.2.14", '$1=="files" && $3=="inventory.academy.test" {print $2}',
        "SOURCE IP NAME\nfiles 203.0.113.4 demo.academy.test\ndns 192.0.2.9 demo.academy.test",
        mastery=True, practice_selector='$1=="files" && $3=="demo.academy.test" {print $2}')


unit("ops-services", "Read-only service inspection")

capture("service-failure", "Classify a failed service start",
        "An overnight task did not start and support has a manager property export.",
        "Report the active state and service result for the captured unit.",
        "Write ActiveState then Result separated by one space.", "systemctl status, systemctl show, systemctl is-active",
        "systemctl status summarizes a loaded unit. systemctl show reports machine-readable properties, and is-active checks runtime activity with an exit status. ActiveState and Result describe different layers. The capture uses key=value lines. Split on equals, store values by key and emit the requested pair at END.",
        "Id=archive-worker.service\nLoadState=loaded\nActiveState=failed\nSubState=failed\nResult=exit-code\nExecMainStatus=2",
        "failed exit-code", 'BEGIN{FS="="} {value[$1]=$2} END{print value["ActiveState"],value["Result"]}',
        "ActiveState=active\nSubState=running\nResult=success")

lab("loaded-enabled", "Reconcile service enablement with activity",
    "A reboot review compares a supplied unit-file tree with a recorded current service state.",
    "Identify the enabled service that was inactive in the saved manager inventory.",
    "Write the full unit name alone.",
    "systemctl list-units, systemctl list-unit-files, systemctl is-enabled",
    "list-units reports loaded state. list-unit-files reports installed definitions and enablement. With --root=DIR, list-unit-files reads unit files and installation symlinks in an ordinary evidence directory. The unit tree never runs. --no-legend suppresses headings and footer lines. The reference extracts inactive units from the report and uses a Bash while read loop to check each exact name with a files-only query.",
    "ledger.service",
    """awk '$2=="inactive" {print $1}' "@CASE@/manager.txt" |
while IFS= read -r unit; do
    if systemctl --root="@CASE@/unit-tree" is-enabled "$unit" >/dev/null 2>&1; then
        printf '%s\\n' "$unit"
    fi
done""",
    """printf '%s\\n' 'practice.service inactive' 'sample.service active' | awk '$2=="inactive" {print $1}'""",
    files={
        "manager.txt": "ledger.service inactive\nsync.service active\nimport.service inactive\n",
        "unit-tree/etc/systemd/system/ledger.service": "[Service]\nExecStart=/bin/true\n",
        "unit-tree/etc/systemd/system/sync.service": "[Service]\nExecStart=/bin/true\n",
        "unit-tree/etc/systemd/system/import.service": "[Service]\nExecStart=/bin/true\n[Install]\nWantedBy=multi-user.target\n",
    },
    links={
        "unit-tree/etc/systemd/system/multi-user.target.wants/ledger.service": "unit-tree/etc/systemd/system/ledger.service",
        "unit-tree/etc/systemd/system/multi-user.target.wants/sync.service": "unit-tree/etc/systemd/system/sync.service",
    },
    sources=("The case directory also contains an inert unit-tree directory beside manager.txt.",),
    area="lib")

capture("service-dependencies", "Identify the required startup dependency",
        "A service handover needs the prerequisite whose failure will prevent startup.",
        "Identify the unit that is both required and ordered before the service.",
        "Write the full unit name alone.", "systemctl list-dependencies, systemctl show",
        "A dependency tree lists related units. Requires is a requirement relation and After controls ordering. A service can use both for the same unit. In the normalized captured properties, the first field names the relation and the second names one unit.",
        "Requires mount-data.service\nWants refresh-cache.service\nAfter refresh-cache.service\nAfter mount-data.service",
        "mount-data.service",
        '$1=="Requires" {needed[$2]=1} $1=="After" && needed[$2] {print $2}',
        "Requires pipe-ready.service\nAfter network.target\nAfter pipe-ready.service")

capture("timer-target", "Identify the workload activated by a timer",
        "A timer fired overnight and support must inspect the triggered unit.",
        "Identify the service activated by cleanup.timer and report its most recent trigger time.",
        "Write service name and the UTC time token separated by one space.",
        "systemctl list-timers",
        "The timer is the scheduling unit. ACTIVATES identifies what it starts, and LAST is the most recent trigger. A future NEXT reading says nothing about the outcome of the last service execution. The normalized export uses ISO 8601 UTC tokens with no spaces.",
        "TIMER ACTIVATES LAST NEXT\ncleanup.timer cleanup-data.service 2026-12-28T02:00Z 2026-12-29T02:00Z\ncheck.timer check.service 2026-12-28T12:00Z 2026-12-29T12:00Z",
        "cleanup-data.service 2026-12-28T02:00Z",
        '$1=="cleanup.timer" {print $2,$3}',
        "TIMER ACTIVATES LAST NEXT\ncleanup.timer prune.service 2026-12-26T03:00Z 2026-12-27T03:00Z")

lab("default-target", "Explain a boot target mismatch",
    "A maintenance ticket compares the default for the next boot with the currently active target.",
    "Identify the configured default target in the supplied unit tree and the observed active target in the captured manager report.",
    "Write configured default then observed active target, separated by one space.",
    "systemctl get-default, systemctl list-units",
    "get-default reports the configured default target. The active target in a running system comes from manager state. Query the supplied inert directory with systemctl --root=DIR get-default. The directory is just files and symlinks. In the report the ACTIVE row labels the observed target. Command substitution captures each reading, and printf with two %s fields writes them in the requested order.",
    "multi-user.target rescue.target",
    """target=$(systemctl --root="@CASE@/unit-tree" get-default)
active=$(awk '$1=="ACTIVE" {print $2}' "@CASE@/manager.txt")
printf '%s %s\\n' "$target" "$active" """,
    """configured=graphical.target; observed=$(printf '%s\\n' 'ACTIVE emergency.target' | awk '$1=="ACTIVE" {print $2}'); printf '%s %s\\n' "$configured" "$observed" """,
    files={
        "manager.txt": "ACTIVE rescue.target\n",
        "unit-tree/etc/systemd/system/multi-user.target": "[Unit]\nDescription=Multi-user target\n",
    },
    links={"unit-tree/etc/systemd/system/default.target": "unit-tree/etc/systemd/system/multi-user.target"},
    sources=("The case directory also contains an inert unit-tree directory beside manager.txt.",),
    area="lib", mastery=True)


unit("ops-packages", "Read-only Debian package administration")

lab("package-payload", "Locate a package-owned executable",
    "Release Engineering needs the installed package payload entry for the shell binary.",
    "Report the installed bash package's executable path ending in /bash from its file inventory.",
    "Write the package-relative path, omitting the leading slash and the optional usr/ prefix.",
    "dpkg -L, dpkg -S",
    "dpkg -L PACKAGE lists recorded payload paths. dpkg -S PATH searches the package database for a path owner. Files created later and alternatives may have no payload entry. The inventory can retain a path spelling that differs from a symlink-resolved on-disk path. Select the file-list entry matching /bin/bash or /usr/bin/bash. The report uses the package-relative bin/bash spelling. In awk, parentheses group alternatives, $ anchors the end and sub removes a matching prefix.",
    "bin/bash",
    r"""dpkg -L bash | awk '/^\/(usr\/)?bin\/bash$/ {sub(/^\/(usr\/)?/,"");print}'""",
    r"""dpkg -L coreutils | awk '/^\/(usr\/)?bin\/ls$/ {sub(/^\/(usr\/)?/,"");print}'""",
    sources=("The installed Debian package database and the installed bash package.",))

capture("package-architecture", "Compare the system and package architectures",
        "A rollout ticket mixes a kernel machine name with Debian architecture labels.",
        "Identify the installed package record that is architecture-independent and report the native package architecture.",
        "Write architecture-independent package name and native Debian architecture separated by one space.",
        "dpkg --print-architecture, dpkg-query",
        "dpkg --print-architecture prints the primary Debian package architecture. uname -m reports the kernel machine string, which uses a different naming convention. dpkg-query can report a package record's Architecture field. all indicates an architecture-independent package. The SYSTEM row comes first and records native dpkg architecture.",
        "SYSTEM amd64\nKERNEL x86_64\nDEPLOY tzdata all\nDEPLOY bash amd64",
        "tzdata amd64", '$1=="SYSTEM" {native=$2} $1=="DEPLOY" && $3=="all" {print $2,native}',
        "SYSTEM arm64\nKERNEL aarch64\nDEPLOY ca-certificates all")

capture("apt-policy", "Identify the APT candidate and priority",
        "Maintenance needs to explain why a package with a newer published version was kept back by policy.",
        "Report the declared candidate version and its priority from the supplied local policy report.",
        "Write version and priority separated by one space.",
        "apt-cache policy",
        "apt-cache policy reports installed and candidate versions and priorities using locally available metadata. A greater version number alone does not override pin priorities. The normalized evidence has a Candidate row followed by version and priority rows. The version strings in the data must be preserved verbatim.",
        "Installed 1:2.1-1\nCandidate 1:2.1-1\nVersion 1:2.2-1 100\nVersion 1:2.1-1 990",
        "1:2.1-1 990", '$1=="Candidate" {v=$2} $1=="Version" && $2==v {print $2,$3}',
        "Installed 3-1\nCandidate 3-2\nVersion 3-2 500\nVersion 3-1 100")

capture("apt-metadata", "Distinguish required and optional package relations",
        "A release note claims that an optional feature is required at installation time.",
        "Identify the declared required dependency in the selected package record.",
        "Write the dependency name alone.",
        "apt-cache depends, apt-cache show",
        "apt-cache show exposes package metadata stanzas for known versions, and apt-cache depends gives a dependency-oriented view. Depends is a required relation. Recommends and Suggests have different meanings. This supplied stanza contains a single unversioned Depends name and separate optional relationships.",
        "Package: archive-agent\nVersion: 2.1-1\nDepends: libarchive13t64\nRecommends: xz-utils\nSuggests: lsof",
        "libarchive13t64", '$1=="Depends:" {print $2}',
        "Package: monitor-sample\nDepends: procps\nRecommends: less")

capture("apt-marks", "Distinguish install reason from upgrade holds",
        "A package is managed automatically but temporarily excluded from upgrades.",
        "Identify the package that is both automatically installed and held.",
        "Write the package name alone.", "apt-mark showmanual, apt-mark showauto, apt-mark showhold",
        "Manual and automatic marks describe installation reason. A hold is a separate selection and can coexist with either mark. The three read-only show queries can return empty results. This case merges labeled query output for a bounded list, with hold rows after install-reason rows.",
        "manual coreutils\nauto libexample1\nauto libother1\nhold libexample1",
        "libexample1", '$1=="auto" {automatic[$2]=1} $1=="hold" && automatic[$2] {print $2}',
        "manual bash\nauto libpractice1\nhold libpractice1")

capture("offline-package-handover", "Distinguish local state from repository availability",
        "A disconnected server must report what is installed and whether repository metadata is available.",
        "Report the installed version of the named package and the observed repository-list state.",
        "Write installed version and the list state separated by one space.",
        "dpkg-query, apt-cache policy",
        "dpkg-query reads installed state from the local database. APT may show the installed version as candidate when no repository indexes are available. That candidate alone does not show repository availability. Report the version from the fully installed record and the independent lists observation.",
        "PKG sync-client installed 2:4.5-1\nCANDIDATE 2:4.5-1\nLISTS absent",
        "2:4.5-1 absent", '$1=="PKG" && $3=="installed" {version=$4} $1=="LISTS" {print version,$2}',
        "PKG sample-agent installed 1.0-2\nCANDIDATE 1.0-2\nLISTS present", mastery=True)


unit("ops-internals", "Linux internals")

capture("kernel-filesystems", "Separate registered filesystems from active mounts",
        "A support checklist must establish support for a filesystem before deployment.",
        "Identify the registered device-backed filesystem in the recorded kernel list.",
        "Write its filesystem type alone.",
        "/proc/filesystems",
        "The kernel's procfs list includes registered filesystems. A nodev prefix indicates that the filesystem does not require a block device. A line containing just a type lacks that prefix. Registration does not establish that a filesystem is currently mounted. awk NF is the number of fields on the current line.",
        "nodev sysfs\nnodev proc\next4\nnodev tmpfs",
        "ext4", 'NF==1 {print $1}', "nodev cgroup2\nxfs\nnodev ramfs")

capture("kernel-boot-scope", "Interpret the recorded root mount intent",
        "A vendor asks whether boot was requested with a writable or read-only root.",
        "Identify the requested access mode and device label from the supplied boot evidence.",
        "Write the access token then the exact root label separated by one space.",
        "/proc/cmdline",
        "Boot parameters are whitespace-separated tokens. The root= parameter identifies the requested root device and the separate ro or rw token requests initial access. This bounded evidence includes only case parameters and contains one root parameter and one access token. awk walks fields using a for loop, and sub removes the fixed leading root= prefix.",
        "quiet root=LABEL=debian-root ro loglevel=3",
        "ro LABEL=debian-root",
        '{for(i=1;i<=NF;i++){if($i=="ro"||$i=="rw") access=$i;if($i~/^root=/){root=$i;sub(/^root=/,"",root)}} print access,root}',
        "root=LABEL=practice-system rw quiet")

lab("descriptor-kind", "Verify a process's private descriptor",
    "A worker keeps an ordinary file open while processing data.",
    "Verify the file type of descriptor 8 opened for the supplied handover note by the current Bash.",
    "Write regular when descriptor 8 leads to a regular file.",
    "/proc/self/fd, stat",
    "A file descriptor is a process-local integer handle. Bash exec 8< FILE opens a source on descriptor 8 without invoking a program. The procfs fd directory exposes descriptor links. A child opening /proc/self refers to that child, so the example uses Bash's own PID through BASHPID. test -f follows the link and checks for a regular file. exec 8<&- closes the descriptor.",
    "regular",
    'exec 8< "@CASE@/handover.txt"\n[[ -f /proc/$BASHPID/fd/8 ]]\nprintf "regular\\n"\nexec 8<&-',
    'exec 7< /etc/os-release; if [[ -f /proc/$BASHPID/fd/7 ]]; then printf "regular\\n"; fi; exec 7<&-',
    files={"handover.txt": "Worker startup notes\n"})

capture("memory-map", "Identify a writable private mapping",
        "A worker memory report needs to identify its private anonymous heap.",
        "Report the permissions and mapping label for the writable heap row.",
        "Write permissions and mapping label separated by one space.",
        "/proc/self/maps, pmap",
        "A process maps virtual address ranges with read, write and execute flags and a private or shared designation. A range size is not necessarily resident memory. A trailing [heap] label identifies the heap. The normalized row keeps the first two values from maps plus the description.",
        "RANGE PERMS LABEL\n00400000-00402000 r-xp /opt/example\n00601000-00604000 rw-p [heap]\n7fff2030-7fff4030 rw-p [stack]",
        "rw-p [heap]", '$2=="rw-p" && $3=="[heap]" {print $2,$3}',
        "RANGE PERMS LABEL\n00500000-00501000 r--p /opt/sample\n00600000-00610000 rw-p [heap]")

capture("process-scope", "Determine whether two workers share a network view",
        "Support is comparing sibling services with similarly named cgroups.",
        "Identify the peer whose network namespace equals the reference worker's namespace.",
        "Write the peer name and its network namespace identifier separated by one space.",
        "lsns, /proc/self/cgroup, /proc/self/status",
        "Namespace membership and cgroup membership describe different boundaries. A namespace ID is compared within the same capture on the same system. A common effective UID does not establish a shared namespace. lsns shows the namespace view that it can inspect. The first data row is the reference and later rows are peers.",
        "WORKER NETNS CGROUP EUID\nreference 4026532250 /work.slice/collector 1000\nhelper 4026532250 /work.slice/helper 1000\nreporter 4026532259 /work.slice/collector 1000",
        "helper 4026532250", 'NR==2 {ns=$2;next} NR>2 && $2==ns {print $1,$2}',
        "WORKER NETNS CGROUP EUID\nreference 100 /service-a 1001\npeer 100 /service-b 1001\nother 120 /service-a 1001")

capture("kernel-resource-scope", "Distinguish an IPC inventory from kernel configuration",
        "Operations needs to verify which IPC objects were present in the captured Workspace view.",
        "Identify the number of shared-memory segments and message queues in the recorded IPC inventory.",
        "Write the two counts in that order separated by one space.",
        "ipcs, lsmod, sysctl, ldconfig -p",
        "ipcs reports System V IPC objects in the current IPC namespace. SHM denotes shared-memory segments and MSG denotes message queues in the normalized export. lsmod lists loaded modules, sysctl reads kernel tunables by key, and ldconfig -p lists cached library names. Those reports describe separate subsystems. Initialize missing counts to zero by adding zero at output.",
        "KIND ID OWNER\nSHM 310 learner\nSHM 315 learner\nSEM 410 learner",
        "2 0",
        '$1=="SHM" {shm++} $1=="MSG" {msg++} END {print shm+0,msg+0}',
        "KIND ID OWNER\nMSG 42 worker\nSEM 80 worker", mastery=True)


unit("ops-configuration", "Configuration audit")

lab("distribution-identity", "Report the installed distribution",
    "A compatibility request must identify the distribution independently of the running kernel.",
    "Read the distribution identifier and version identifier from the installed release file.",
    "Write the distribution ID and version ID separated by one space.",
    "/etc/os-release",
    "The os-release file defines distribution data as key=value assignments. ID is the machine-readable distribution name and VERSION_ID identifies its version. Decode optional surrounding quotes as data. This exercise requests these two simple ASCII values on the supported Debian baseline. awk separates the key on equals and gsub removes surrounding double quotes from the selected value.",
    "debian 13",
    """awk -F= '$1=="ID" || $1=="VERSION_ID" {v=$2;gsub(/^"|"$/,"",v);a[$1]=v} END {print a["ID"],a["VERSION_ID"]}' /etc/os-release""",
    """printf '%s\\n' 'ID=practice' 'VERSION_ID="7"' | awk -F= '{v=$2;gsub(/^"|"$/,"",v);a[$1]=v} END {print a["ID"],a["VERSION_ID"]}'""",
    sources=("The installed `/etc/os-release` file.",))

capture("account-group", "Reconcile a local account with its primary group",
        "A file-access audit needs the primary group named by a local account entry.",
        "Identify the primary group name for the account named archive.",
        "Write the group name alone.",
        "/etc/passwd, /etc/group",
        "In a passwd row the fourth colon-delimited field is primary GID. In a group row the third field is GID and the fourth lists explicitly configured members. Primary membership can exist without an occurrence in that explicit list. The case prefixes each line with PASSWD or GROUP and a colon, shifting the original columns by one.",
        "PASSWD:archive:x:1701:1903:Archive Worker:/srv/archive:/bin/bash\nGROUP:report:x:1904:archive\nGROUP:ingest:x:1903:",
        "ingest",
        'BEGIN{FS=":"} $1=="PASSWD" && $2=="archive" {gid=$5} $1=="GROUP" && $4==gid {print $2}',
        "PASSWD:archive:x:1861:980:Worker:/var/empty:/bin/sh\nGROUP:staff:x:980:")

capture("account-defaults", "Audit account-creation and shell policy",
        "A deployment checklist compares a proposed local account ID and shell with the recorded defaults.",
        "Determine whether UID 1750 falls within the configured regular account range and /bin/bash is listed.",
        "Write eligible only when both checks pass, or review otherwise.",
        "/etc/login.defs, /etc/shells",
        "UID_MIN and UID_MAX are account-creation defaults for ordinary allocation, not a restriction on already existing accounts. /etc/shells lists recognized shell paths and does not by itself guarantee logins. This case normalizes the two UID defaults and lists each accepted shell after SHELL.",
        "UID_MIN 1000\nUID_MAX 60000\nSHELL /bin/sh\nSHELL /bin/bash",
        "eligible",
        '{v[$1]=$2} $1=="SHELL" && $2=="/bin/bash" {shell=1} END {print (1750>=v["UID_MIN"] && 1750<=v["UID_MAX"] && shell?"eligible":"review")}',
        "UID_MIN 2000\nUID_MAX 60000\nSHELL /bin/bash")

capture("service-port-registry", "Distinguish a port from an IP protocol number",
        "An incident ticket calls both the port and the transport protocol 'the protocol number'.",
        "Report the port of the requested registry service and the IP protocol number of its transport.",
        "Write port then protocol number separated by one space.",
        "/etc/services, /etc/protocols",
        "A services entry maps a service name to port/transport. A protocols entry maps a protocol name to its IP protocol number. A registry entry is independent of any live listener. The case prefixes each registry with SERVICE or PROTOCOL and names exactly one desired service on the first row. awk split divides port/transport at the slash.",
        "TARGET warehouse\nSERVICE warehouse 9443/tcp\nSERVICE discovery 5353/udp\nPROTOCOL tcp 6\nPROTOCOL udp 17",
        "9443 6",
        '$1=="TARGET" {name=$2} $1=="SERVICE" && $2==name {split($3,entry,"/")} $1=="PROTOCOL" && $2==entry[2] {print entry[1],$3}',
        "TARGET audit\nSERVICE audit 4015/udp\nPROTOCOL udp 17")

capture("resolver-policy", "Trace a short hostname through NSS",
        "A local lookup returned an address that differs from the upstream service record.",
        "Report the first source and the search suffix available if the request reaches DNS.",
        "Write first source and search suffix separated by one space.",
        "/etc/nsswitch.conf, /etc/resolv.conf, /etc/hosts",
        "The hosts entry in nsswitch.conf orders hostname sources. A bracketed action can change whether lookup continues after a source result. The resolver's search suffix is used for eligible short names when the lookup reaches DNS. An entry from files can satisfy the lookup before DNS. The supplied view contains one search suffix and lists local hosts entries separately.",
        "hosts: files [SUCCESS=return] dns\nsearch corp.academy.test\n127.0.0.1 localhost",
        "files corp.academy.test",
        '$1=="hosts:" {first=$2} $1=="search" {print first,$2}',
        "hosts: dns files\nsearch lab.academy.test", mastery=True)


if __name__ == "__main__":
    if len(fragment["exercises"]) != 50:
        raise SystemExit("Expected exactly 50 required activities")
    (DIRECTORY / "curriculum.json").write_text(json.dumps(fragment, ensure_ascii=False, indent=2) + "\n")
