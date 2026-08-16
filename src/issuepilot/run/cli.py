from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import typer

from issuepilot.core.github_workflow import (
    GitHubAnalysisArtifact,
    load_analysis_artifact,
    publish_analysis,
    run_github_analysis,
)
from issuepilot.core.models import ModelConfig
from issuepilot.core.runner import main as legacy_main
from issuepilot.engines.mini_engine import MiniEngine
from issuepilot.integrations.github import (
    AllowedRepositories,
    GitHubPublisher,
    GitHubReader,
    PreparedRepository,
)

app = typer.Typer(help="IssuePilot issue-to-patch workflows.", no_args_is_help=True)


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def legacy(ctx: typer.Context) -> None:
    """Run the legacy state-machine CLI."""
    raise typer.Exit(legacy_main(list(ctx.args)))


@app.command()
def fix(
    issue_url: str = typer.Argument(..., help="Public GitHub issue URL."),
    engine: str = typer.Option("mini", help="Execution engine (mini only for public issues)."),
    environment: str = typer.Option(
        "docker",
        "--env",
        "--environment",
        help="Execution environment (docker only for public issues).",
    ),
    docker_image: str | None = typer.Option(None, help="Container image required for docker execution."),
    test_command: str | None = typer.Option(None, help="Command independently run against the patch."),
    model: str | None = typer.Option(None, help="Override ISSUEPILOT_LLM_MODEL."),
    max_cost: float = typer.Option(3.0, min=0.01, help="Hard outer model cost limit in USD."),
    max_retries: int = typer.Option(3, min=1, help="Maximum outer attempts."),
    reviewer_mode: str = typer.Option("llm", help="Reviewer mode: llm or rule."),
    ref: str | None = typer.Option(None, help="Repository branch or tag to analyze."),
    output_dir: Path = typer.Option(Path("reports/github"), help="Dry-run artifact directory."),
    open_pr: bool = typer.Option(False, help="Explicitly publish the resulting PR or issue comment."),
) -> None:
    """Analyze an allowlisted issue; remote writes are off unless --open-pr is set."""

    if engine != "mini":
        raise typer.BadParameter("public GitHub issue execution requires the mini engine.", param_hint="--engine")
    if environment != "docker":
        raise typer.BadParameter(
            "public GitHub issue execution requires the docker sandbox.",
            param_hint="--environment",
        )
    if reviewer_mode not in {"llm", "rule"}:
        raise typer.BadParameter("reviewer-mode must be 'llm' or 'rule'.", param_hint="--reviewer-mode")
    if environment == "docker" and not docker_image:
        raise typer.BadParameter("--docker-image is required for docker execution.")

    model_config = ModelConfig.from_env()
    if model:
        model_config = replace(model_config, model_name=model)

    def build_engine(prepared: PreparedRepository) -> MiniEngine:
        options = docker_environment_options(prepared.path, image=docker_image or "")
        return MiniEngine(
            model_config,
            environment="docker",
            environment_options=options,
        )

    outcome = run_github_analysis(
        issue_url,
        reader=GitHubReader(),
        allowlist=AllowedRepositories.from_env(),
        engine_builder=build_engine,
        output_dir=output_dir,
        test_command=test_command,
        environment="docker",
        max_cost=max_cost,
        max_retries=max_retries,
        reviewer_mode=reviewer_mode,  # type: ignore[arg-type]
        ref=ref,
    )
    result: dict[str, Any] = {
        "status": outcome.state.status,
        "failure_type": outcome.state.failure_type,
        "model_cost": outcome.state.model_cost,
        "artifact": str(outcome.artifact_path),
        "draft_kind": outcome.artifact.draft.kind,
        "published": False,
    }
    if open_pr:
        _print_publication_intent(outcome.artifact)
        token = os.environ.get("GITHUB_TOKEN", "")
        publisher = GitHubPublisher(token)
        publication = publish_analysis(
            outcome.artifact,
            publisher=publisher,
            git_token=token,
        )
        result.update(published=True, remote_url=publication.remote_url)
    typer.echo(json.dumps(result, indent=2))


@app.command("publish")
def publish_command(
    artifact: Path = typer.Argument(..., exists=True, dir_okay=False),
    open_pr: bool = typer.Option(False, help="Required acknowledgement for remote writes."),
) -> None:
    """Publish a previously generated analysis artifact in a fresh worktree."""

    analysis = load_analysis_artifact(artifact)
    if not open_pr:
        typer.echo(
            json.dumps(
                {
                    "published": False,
                    "draft_kind": analysis.draft.kind,
                    "message": "Dry run only; pass --open-pr to allow remote writes.",
                },
                indent=2,
            )
        )
        return
    token = os.environ.get("GITHUB_TOKEN", "")
    _print_publication_intent(analysis)
    publisher = GitHubPublisher(token)
    result = publish_analysis(analysis, publisher=publisher, git_token=token)
    typer.echo(
        json.dumps(
            {
                "published": True,
                "kind": result.kind,
                "branch_name": result.branch_name,
                "commit_sha": result.commit_sha,
                "remote_url": result.remote_url,
            },
            indent=2,
        )
    )


def docker_environment_options(repo_path: str | Path, *, image: str) -> dict[str, Any]:
    """Bind the host clone without forwarding host credentials into agent commands."""

    resolved = Path(repo_path).resolve()
    if "," in str(resolved):
        raise ValueError("Docker bind-mount paths cannot contain commas.")
    options: dict[str, Any] = {
        "image": image,
        "cwd": "/workspace",
        "run_args": ["--rm", "--mount", f"type=bind,src={resolved},dst=/workspace"],
        "forward_env": [],
    }
    require_isolated_docker_credentials(options)
    return options


def require_isolated_docker_credentials(options: dict[str, Any]) -> None:
    forbidden = {
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "ISSUEPILOT_LLM_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
    }
    forwarded = {str(name).upper() for name in options.get("forward_env", [])}
    configured = {str(name).upper() for name in options.get("env", {})}
    exposed = sorted(forbidden & (forwarded | configured))
    if exposed:
        raise ValueError(f"Docker agent environment cannot receive credentials: {', '.join(exposed)}")


def _print_publication_intent(analysis: GitHubAnalysisArtifact) -> None:
    draft = analysis.draft
    typer.echo(
        json.dumps(
            {
                "event": "publication_intent",
                "kind": draft.kind,
                "branch_name": draft.branch_name,
                "changed_files": list(draft.changed_files),
                "patch_sha256": draft.patch_sha256,
            },
            indent=2,
        )
    )
