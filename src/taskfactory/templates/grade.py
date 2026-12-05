"""Work out the agent's score from the test results (runs inside every task).

- If any of click's existing tests broke  -> 0.0
- If all the new feature tests pass       -> 1.0
- Otherwise                               -> the share of new tests that pass
"""

import argparse
import json
import os


def compute_reward(results, fail_to_pass, pass_to_pass):
    p2p_failed = [t for t in pass_to_pass if results.get(t) != "passed"]
    f2p_passed = [t for t in fail_to_pass if results.get(t) == "passed"]

    if p2p_failed or not fail_to_pass:
        reward = 0.0
    elif len(f2p_passed) == len(fail_to_pass):
        reward = 1.0
    else:
        reward = len(f2p_passed) / len(fail_to_pass)

    details = {
        "reward": reward,
        "fail_to_pass_total": len(fail_to_pass),
        "fail_to_pass_passed": len(f2p_passed),
        "fail_to_pass_failing": [t for t in fail_to_pass if t not in f2p_passed],
        "pass_to_pass_total": len(pass_to_pass),
        "pass_to_pass_failed": len(p2p_failed),
        "pass_to_pass_failing": p2p_failed[:50],
    }
    return reward, details


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True)
    ap.add_argument("--fail-to-pass", required=True)
    ap.add_argument("--pass-to-pass", required=True)
    ap.add_argument("--reward", required=True)
    ap.add_argument("--details", required=True)
    a = ap.parse_args()

    results = {}
    if os.path.exists(a.results):
        with open(a.results, encoding="utf-8") as f:
            results = json.load(f)

    with open(a.fail_to_pass, encoding="utf-8") as f:
        fail_to_pass = json.load(f)
    with open(a.pass_to_pass, encoding="utf-8") as f:
        pass_to_pass = json.load(f)

    reward, details = compute_reward(results, fail_to_pass, pass_to_pass)

    with open(a.reward, "w", encoding="utf-8") as f:
        f.write(f"{reward}\n")
    with open(a.details, "w", encoding="utf-8") as f:
        json.dump(details, f, indent=2)

    print(json.dumps({k: v for k, v in details.items() if not k.endswith("ing")}))
    print(f"reward: {reward}")


if __name__ == "__main__":
    main()
