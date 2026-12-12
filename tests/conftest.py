"""Test defaults: the legacy suites run the single-file mode over plain http; SaaS suites switch config.MODE."""
import os

os.environ.setdefault("FLATSPLIT_MODE", "single")
os.environ.setdefault("FLATSPLIT_PUBLIC", "0")
os.environ.setdefault("FLATSPLIT_LLM_PROVIDER", "off")
os.environ.setdefault("FLATSPLIT_CA_SOURCE", "env")
