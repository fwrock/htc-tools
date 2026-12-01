"""Emit the SimEDaPE catalogue after an HTC scenario's actor sources are complete."""
import json
from pathlib import Path
import runpy


def write_streets_csv(output_dir):
    output_dir = Path(output_dir)
    manifest = json.loads((output_dir / 'simulation.json').read_text())
    if not any(source.get('classType', '').rsplit('.', 1)[-1] == 'Link'
               for source in manifest.get('actorsDataSources', [])):
        return None
    # Keep repair and generation on exactly the same ID/unit/validation contract.
    exporter = Path(__file__).resolve().parents[2] / 'scripts/export-simedape-streets.py'
    result = runpy.run_path(str(exporter))['export'](
        output_dir, output_dir / 'streets.csv', overwrite=True)
    print(f"  streets.csv: {result['roads']:,} HTC roads (free speed in m/s)")
    return result
