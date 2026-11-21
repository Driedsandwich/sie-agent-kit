import argparse
from .generator import generate

parser = argparse.ArgumentParser(description="Export a synthetic India trade world")
parser.add_argument("--seed", type=int, default=7)
parser.add_argument("--output", required=True)
args = parser.parse_args()
generate(args.seed, output_dir=args.output)
