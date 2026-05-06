# Reviewer Design

## Reviewer Role

The Reviewer Agent is a semantic checker and retry planner. It should not be the only source of truth for success.

Final success requires:

```text
patch_apply_ok == True
test_passed == True
review_passed == True
```

The Reviewer should fail closed. If it cannot verify an acceptance criterion from the patch, context, or test output, it should mark the run as not passed.

## Reviewer Input

- Issue title and body
- Intent
- Acceptance criteria
- Context chunks
- Unified diff patch
- Changed files
- Test command
- Test stdout
- Test stderr
- Failing tests

## Reviewer Output

The output must be strict JSON:

```json
{
  "passed": false,
  "criteria_results": [
    {
      "criterion": "The parser should handle default values containing ':'",
      "satisfied": false,
      "evidence": "tests/test_parser.py::test_default_value_with_colon failed",
      "reason": "The patch changed parser splitting logic, but the target regression test still fails."
    }
  ],
  "risk_files": ["src/dotenv/parser.py"],
  "blocking_issues": ["Test failure remains in parser default value handling."],
  "failure_type": "test_failure",
  "retry_instruction": "Update the parser to split only on the first default marker and add or satisfy the colon default regression case."
}
```

## Prompt Draft

```text
You are the Reviewer Agent in an Issue-to-PR Coding Agent system.

Your task is to review whether the current patch satisfies the issue's acceptance criteria.
You must not rewrite the code. You must only review, classify risk, and give retry instructions.

Inputs:
- Issue title
- Issue body
- Intent
- Acceptance criteria
- Context chunks
- Unified diff patch
- Changed files
- Test command
- Test stdout
- Test stderr
- Failing tests

Judgment rules:
1. If the patch cannot be applied, passed must be false.
2. If tests failed, passed must be false.
3. If any acceptance criterion cannot be verified using patch, context, or test output, passed must be false.
4. Evidence must cite patch content, changed files, context, or test output.
5. Do not assume behavior that is not shown in the evidence.
6. Do not produce a new patch.
7. retry_instruction must be concrete enough for the Coder Agent to act on in the next attempt.

Return strict JSON only:
{
  "passed": true or false,
  "criteria_results": [
    {
      "criterion": "...",
      "satisfied": true or false,
      "evidence": "...",
      "reason": "..."
    }
  ],
  "risk_files": ["..."],
  "blocking_issues": ["..."],
  "failure_type": "none | patch_error | test_failure | review_failed | context_missing | wrong_file | unknown",
  "retry_instruction": "..."
}
```

## Reliability Improvements

The MVP should include these guardrails:

- JSON schema validation for Reviewer output.
- If Reviewer output cannot be parsed, mark `review_passed = False`.
- If `test_passed = False`, force `review_passed = False` even when the LLM says passed.
- If `changed_files` is empty, force `review_passed = False`.
- If no acceptance criteria exist, Planner should generate at least one observable criterion from the issue.

## Failure Categories

| Category | Meaning | Next action |
| --- | --- | --- |
| `patch_error` | Diff is invalid or cannot be applied | Retry Coder with patch application error |
| `test_failure` | Patch applied but tests failed | Retry Coder with test output |
| `review_failed` | Tests passed but semantic criteria are not satisfied | Retry Coder with reviewer instruction |
| `context_missing` | Required file or behavior was not in context | Re-run Locator with expanded keywords |
| `wrong_file` | Patch changed unrelated files | Re-run Locator and then Coder |
| `max_retry` | Retry budget exhausted | Stop and report failure |
| `unknown` | Cannot classify reliably | Stop or retry once with conservative instruction |

