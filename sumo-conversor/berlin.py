#!/usr/bin/env python3
"""Download BeST v2 or use a local copy, then create a SUMO-reference HTC package."""
import argparse
import json
from pathlib import Path
import sys
import urllib.request
import zipfile

from convert_sumo import main as convert_main
from run_reference import sha256

URL = "https://www.dcaiti.tu-berlin.de/research/simulation/downloads/get/best-scenario-v2.zip"
SOURCE = "https://github.com/mosaic-addons/best-scenario"


def extract(archive, target):
    target = target.resolve()
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            dest = (target / info.filename).resolve()
            if not dest.is_relative_to(target):
                raise ValueError(f"Unsafe archive member: {info.filename}")
        z.extractall(target)


def main():
    p = argparse.ArgumentParser(description=__doc__, epilog="Remaining flags are passed to convert_sumo.py. Full demand is the default; use --max-vehicles for a smoke scenario.")
    p.add_argument("--source", type=Path, default=Path(__file__).parent / "input/berlin")
    p.add_argument("--download", action="store_true", help="Download public BeST v2 (~440 MiB), without the optional statistics query")
    p.add_argument("--archive", type=Path, help="Use an already downloaded BeST zip")
    p.add_argument("--output", type=Path, required=True)
    args, rest = p.parse_known_args()
    source = args.source.resolve()
    source.mkdir(parents=True, exist_ok=True)
    archive = args.archive
    if args.download and not (source / "berlin.sumocfg").exists():
        archive = source / "best-scenario-v2.zip"
        print(f"Downloading {URL}", flush=True)
        urllib.request.urlretrieve(URL, archive)
    if archive:
        extract(archive, source)
        digest = sha256(archive)
        (source / "download_provenance.json").write_text(json.dumps({"url": URL, "sha256": digest}, indent=2) + "\n")
    if not (source / "berlin.sumocfg").is_file():
        p.error("Missing berlin.sumocfg: use --download, --archive or --source with extracted BeST inputs")
    # Scope the first converter to motorized private transport; do not turn buses into cars.
    convert_main(["--sumocfg", str(source / "berlin.sumocfg"), "--route-files", str(source / "berlin.rou.gz"),
                  "--output", str(args.output), "--name", "Berlin BeST v2 (passenger reference)", *rest])
    (args.output / "ATTRIBUTION.md").write_text(
        "# Berlin SUMO Traffic (BeST)\n\n"
        f"Source: {SOURCE}\n\nScenario data: Creative Commons Attribution 4.0 International.\n\n"
        "Schrab, K., Protzmann, R., Radusch, I. (2023). A Large-Scale Traffic Scenario of Berlin "
        "for Evaluating Smart Mobility Applications. https://doi.org/10.1007/978-3-031-23721-8_24\n\n"
        "This derived package selects passenger demand; bus traffic is excluded from both generated inputs. "
        "Consult parity_report.json for conversion differences.\n")


if __name__ == "__main__":
    main()
