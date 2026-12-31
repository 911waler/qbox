"""Compatibility entry point for existing LDOS source records and scripts."""
import sys

from .projection_provenance import main, plot_logs as plot_logs, references as references, workflow as workflow


if __name__ == "__main__":
    main("ldos", *sys.argv[1:])
