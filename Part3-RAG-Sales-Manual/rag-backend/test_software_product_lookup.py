"""Quick tests for software_product_lookup.py"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from software_product_lookup import (
    find_pids_in_query, is_software_query, search_by_name, software_collection
)

# collection naming
assert software_collection("5765-H39") == "rag_software_5765_h39"
assert software_collection("5770-SS1") == "rag_software_5770_ss1"
print("collection naming: OK")

# PID detection in query
pids = find_pids_in_query("What is the lifecycle of 5770-SS1?")
assert "5770-SS1" in pids, f"expected 5770-SS1 in {pids}"
pids2 = find_pids_in_query("How much memory does the E980 support?")
assert pids2 == [], f"expected empty, got {pids2}"
print("find_pids_in_query: OK")

# Software signal detection
assert is_software_query("Can I move my PowerHA licence to another server?"), "PowerHA should be software"
assert is_software_query("What are the AIX 7.3 requirements?"), "AIX should be software"
assert not is_software_query("What PCIe adapters does the E980 support?"), "PCIe adapters should be hardware"
assert not is_software_query("When is the S1022 withdrawn from marketing?"), "S1022 lifecycle should be hardware"
print("is_software_query: OK")

# Name search
matches = search_by_name("PowerHA")
pids_found = [p for p, _ in matches]
assert "5765-H37" in pids_found or "5765-H39" in pids_found or "5770-HAS" in pids_found, \
    f"PowerHA PIDs not found in {pids_found[:5]}"
print(f"search_by_name('PowerHA'): {len(matches)} matches, top 3: {matches[:3]}")

matches2 = search_by_name("PowerSC")
pids2 = [p for p, _ in matches2]
assert "5765-SC2" in pids2, f"5765-SC2 not found in {pids2}"
print(f"search_by_name('PowerSC'): {len(matches2)} matches, top 3: {matches2[:3]}")

matches3 = search_by_name("IBM i backup recovery")
print(f"search_by_name('IBM i backup recovery'): {len(matches3)} matches, top 3: {matches3[:3]}")

matches4 = search_by_name("BRMS backup recovery media services")
print(f"search_by_name('BRMS backup'): {len(matches4)} matches, top 3: {matches4[:3]}")

# Bare "IBM i" is the operating system; BRMS expands to its full name
assert [p for p, _ in search_by_name("When will IBM i 7.4 stop being supported?")] == ["5770-SS1"]

assert [p for p, _ in search_by_name("When is IBM i 7.4 withdrawn from marketing?")] == ["5770-SS1"]
assert "5770-BR1" in [p for p, _ in search_by_name("Tell me about BRMS")]

# Question wording is ignored, the version number narrows the list, and weaker matches are dropped
aix73 = [p for p, _ in search_by_name("What are the AIX 7.3 requirements?")]
assert aix73 and all(p.startswith("5765-") for p in aix73) and "5765-H39" not in aix73, aix73
assert "5765-DRG" not in [p for p, _ in search_by_name("IBM i backup recovery")]

# No false positives
matches5 = search_by_name("E980 maximum memory")
print(f"search_by_name('E980 maximum memory'): {len(matches5)} matches (expected 0 or few)")

print("\nAll tests passed.")
