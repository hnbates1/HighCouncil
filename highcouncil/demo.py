"""Scripted disagreement used by the demo CLI and tests."""

from highcouncil.models import (
    Claim,
    ClaimType,
    Critique,
    CritiqueItem,
    IndependentAnswer,
    Rebuttal,
)

ALPHA_CLAIM = "ALPHA_CLAIM_ADAPTATION"
BETA_CLAIM = "BETA_CLAIM_REPLICATORS"
GAMMA_CLAIM = "GAMMA_CLAIM_ADAPTATION_SUPPORT"


def _answer(position: str, claim_id: str, claim: str, assumption: str, confidence: float) -> str:
    payload = IndependentAnswer(
        position=position,
        confidence=confidence,
        key_claims=[
            Claim(
                claim_id=claim_id,
                text=claim,
                claim_type=ClaimType.speculation,
                support="in-universe reasoning, not a measured fact",
            )
        ],
        assumptions=[assumption],
    )
    return payload.model_dump_json()


def dissenting_pair(question: str) -> dict[str, dict[str, str]]:
    """Two participants who do not converge. Synthesis must keep both."""

    alpha = {
        "independent": _answer(
            f"The Borg prevail on this question: {question}",
            ALPHA_CLAIM,
            "Adaptation overcomes a fixed opposing technology.",
            "Assume adaptation stays ahead of the opponent's countermeasures.",
            0.42,
        ),
        "critique": Critique(
            critiques=[
                CritiqueItem(
                    target_participant_id="beta",
                    target_claim_id=BETA_CLAIM,
                    objection="Replicator rewriting is asserted without a limit on adaptation.",
                    severity="high",
                )
            ],
            concessions=[],
        ).model_dump_json(),
        "rebuttal": Rebuttal(
            revised_position=f"The Borg prevail on this question: {question}",
            changed=False,
            why="The critique does not show a bound on adaptation.",
            remaining_disagreements=[
                "Whether adaptation outruns replicator rewriting is unsettled."
            ],
        ).model_dump_json(),
    }
    beta = {
        "independent": _answer(
            f"The Asurans prevail on this question: {question}",
            BETA_CLAIM,
            "Replicator technology can rewrite an opponent faster than adaptation.",
            "Assume rewriting reaches core systems before adaptation responds.",
            0.55,
        ),
        "critique": Critique(
            critiques=[
                CritiqueItem(
                    target_participant_id="alpha",
                    target_claim_id=ALPHA_CLAIM,
                    objection="Adaptation is not shown to survive a rewrite of its own pattern.",
                    severity="high",
                )
            ],
            concessions=[],
        ).model_dump_json(),
        "rebuttal": Rebuttal(
            revised_position=f"The Asurans prevail on this question: {question}",
            changed=False,
            why="The objection to rewriting was not answered.",
            remaining_disagreements=[
                "Whether adaptation outruns replicator rewriting is unsettled."
            ],
        ).model_dump_json(),
    }
    return {"alpha": alpha, "beta": beta}


def majority_shape_scripts(question: str) -> dict[str, dict[str, str]]:
    """Two participants share a position and one dissents. The dissenter stays."""

    pair = dissenting_pair(question)
    gamma = {
        "independent": _answer(
            f"The Borg prevail on this question: {question}",
            GAMMA_CLAIM,
            "A second line of reasoning also favors adaptation.",
            "Assume the second line is independent of the first.",
            0.4,
        ),
        "critique": Critique(
            critiques=[],
            concessions=["Numbers alone do not decide the question."],
        ).model_dump_json(),
        "rebuttal": Rebuttal(
            revised_position=f"The Borg prevail on this question: {question}",
            changed=False,
            why="No critique forced a revision.",
            remaining_disagreements=[],
        ).model_dump_json(),
    }
    return {"alpha": pair["alpha"], "beta": pair["beta"], "gamma": gamma}
