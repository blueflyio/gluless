"""GluLess runtime: the next-valid-action loop.

    Observe -> Evaluate Goal -> Propose -> Authorize -> Execute -> Observe ...

Deterministic ownership lives here (limits, evidence, results, events).
The first READ utility observes. Which MUTATION runs next is a planner's
choice (gluless.planner), made from a menu of actions the Limits permit and
re-authorized here before anything is sent. Planners are replaceable without
changing the contract or the authority path.
"""
import dataclasses
import json
import time
from typing import Any, Callable, Dict, List, Optional

from ag_ui.core import (
    BaseEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from pydantic import BaseModel

from gluless import goals, ir, validate
from gluless import responses as response_validation
from gluless.bindings import UtilityResolver
from gluless.budgets import BudgetAccount, BudgetExceededError, reported_tokens
from gluless.evidence import EVIDENCE_FORMAT, Evidence, EvidenceBuilder, ledger_genesis
from gluless.limits import EFFECT_ALLOW, EFFECT_APPROVAL, EFFECT_UNPROVEN, LimitDecision, LimitEvaluator
from gluless.models import Approval, ApprovalDecision, Contract, Goal, Utility, UtilityType
from gluless.planner import GoalDirectedPlanner, Planner, PlannerError, PlanView, build_menu
from gluless.results import Result, ResultBuilder
from gluless.runstore import RunStore
from gluless.signing import Signer


class LimitViolationError(Exception):
    pass


class GoalUnsatisfiableError(Exception):
    pass


class ResponseValidationError(Exception):
    """A capability answered outside its declared responses. Fail closed."""


class EvidencePolicyError(Exception):
    """Goals hold, but the contract's evidence policy is not met. Not done."""


class ApprovalBindingError(Exception):
    """An approval that does not bind to this run's exact contract and pending
    action. Nothing is invoked; the run stays waiting for a valid approval."""


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, BaseModel):  # IR nodes (gluless.models) are Pydantic v2
        return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    return obj


class GluLessRuntime:
    def __init__(
        self,
        contract: Contract,
        on_event: Optional[Callable[[BaseEvent], None]] = None,
        thread_id: str = "default-thread",
        run_id: str = "default-run",
        clock: Callable[[], float] = time.monotonic,
        planner: Optional[Planner] = None,
        signer: Optional[Signer] = None,
    ):
        self.contract = contract
        #: Runtime identity. When set, every persisted snapshot and the Result carry an
        #: attestation over (contract, run, ledger_head, status) signed as its did:key.
        self.signer: Optional[Signer] = signer if signer is not None else Signer.from_env()
        self.on_event = on_event
        self.thread_id = thread_id
        self.run_id = run_id
        self.world_state: Dict[str, Any] = {}
        self.limit_decisions: List[LimitDecision] = []
        self.invocations: List[Dict[str, Any]] = []
        self.evidence_list: List[Evidence] = []
        self.approvals: List[Dict[str, Any]] = []
        self.contract_ref = ir.contract_id_ref(contract)
        self.clock = clock
        self.budget: Optional[BudgetAccount] = None
        self.planner: Planner = planner or GoalDirectedPlanner()
        #: Every planning decision: what was offered, what was chosen, and its digest.
        self.plan: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ events
    def _emit(self, event: BaseEvent) -> None:
        if self.on_event:
            if event.timestamp is None:
                event.timestamp = int(time.time() * 1000)
            self.on_event(event)

    def _step(self, name: str, started: bool) -> None:
        if started:
            self._emit(StepStartedEvent(type=EventType.STEP_STARTED, step_name=name))
        else:
            self._emit(StepFinishedEvent(type=EventType.STEP_FINISHED, step_name=name))

    # ------------------------------------------------------------------- goals
    @staticmethod
    def evaluate_goal(state: Dict[str, Any], goal: Goal) -> bool:
        """Evaluate a Goal in the goal language (gluless.goals) against observed
        state. An expression outside the language is never True."""
        try:
            return goals.evaluate(goal.expression, state)
        except goals.GoalSyntaxError:
            return False

    def _check_evidence(self, state: Dict[str, Any], observation: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Evaluate the evidence policy's required assertions against the
        re-observed state plus the observation's own response facts."""
        context = dict(state)
        context["response"] = observation
        policy = self.contract.evidence_policy
        required = set(policy.required) if policy.required is not None else None
        checks = []
        for req in self.contract.evidence_requirements:
            if required is not None and req.id not in required:
                continue
            checks.append({"id": req.id, "assertion": req.assertion, "passed": goals.evaluate(req.assertion, context)})
        return checks

    # --------------------------------------------------------------- execution
    def _invoke(
        self,
        utility,
        kind: str,
        step: int,
        execute: Callable[[], Dict[str, Any]],
        method: str,
        path: str,
        responses: Optional[Dict[str, Any]] = None,
    ):
        """Run one invocation. `responses` is the declared transport.responses to
        enforce; None only for the in-process test executors, which have no wire."""
        tool_call_id = f"call_{utility.id}_{kind}_{step}"
        self._emit(ToolCallStartEvent(type=EventType.TOOL_CALL_START, tool_call_id=tool_call_id, tool_call_name=utility.id))
        res = execute()
        check = None
        if responses is not None and "error" not in res:
            check = response_validation.check(responses, int(res.get("status_code") or 0), res.get("body"))
        record = {"utility": utility.id, "method": method, "path": path, "status_code": res.get("status_code"), "type": kind}
        tokens = reported_tokens(res.get("body"))
        if tokens is not None:
            record["tokens"] = tokens
            if self.budget is not None:
                self.budget.charge_tokens(tokens)
        if check is not None:
            record["response_valid"] = check.valid
            record["response_schema_checked"] = check.schema_checked
            record["response_matched"] = check.matched
            if check.errors:
                record["response_errors"] = check.errors
        self.invocations.append(record)
        self._emit(ToolCallEndEvent(type=EventType.TOOL_CALL_END, tool_call_id=tool_call_id))
        self._emit(
            ToolCallResultEvent(
                type=EventType.TOOL_CALL_RESULT,
                message_id=f"msg_{kind}_{step}",
                tool_call_id=tool_call_id,
                content=json.dumps(res.get("body")),
            )
        )
        if "error" in res:
            raise RuntimeError(f"{kind} failed for {utility.id}: {res['error']}")
        if check is not None and not check.valid:
            raise ResponseValidationError(
                f"{kind} response from {utility.id} violates its declared responses: {'; '.join(check.errors)}"
            )
        return res

    def _result(
        self,
        status: str,
        details: str,
        failure: Optional[str] = None,
        pending: Optional[Dict[str, Any]] = None,
    ) -> Result:
        return ResultBuilder.build(
            run_id=self.run_id,
            contract_id=self.contract.id,
            status=status,
            goal_status={"satisfied": status == "satisfied", "details": details},
            invocations=self.invocations,
            limit_decisions=self.limit_decisions,
            evidence=self.evidence_list,
            failure=failure,
            final_state=self.world_state.copy(),
            contract_ref=self.contract_ref,
            pending_approval=pending,
            approvals=self.approvals,
            budget=self.budget.report() if self.budget is not None else {},
            plan=self.plan,
            ledger_head=self._ledger_head(),
            attestation=self._attest(status),
        )

    def _attest(self, status: str) -> Optional[Dict[str, Any]]:
        if self.signer is None:
            return None
        return self.signer.attest(self.contract_ref, self.run_id, self._ledger_head(), status)

    def _finish(self, result: Result) -> Result:
        self._emit(
            RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id=self.thread_id, run_id=self.run_id, result=_jsonable(result))
        )
        return result

    # ------------------------------------------------------------ run state
    def _snapshot(self, status: str, step: int, pending: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "contract_ref": self.contract_ref,
            "status": status,
            "step": step,
            "pending": pending,
            "world_state": self.world_state,
            "invocations": self.invocations,
            "limit_decisions": [dataclasses.asdict(d) for d in self.limit_decisions],
            "evidence": [dataclasses.asdict(e) for e in self.evidence_list],
            "approvals": self.approvals,
            "budget": self.budget.to_state() if self.budget is not None else {},
            "plan": self.plan,
            "ledger_head": self._ledger_head(),
            "attestation": self._attest(status),
        }

    def _restore(self, state: Dict[str, Any]) -> None:
        self.world_state = dict(state["world_state"])
        self.invocations = list(state["invocations"])
        self.limit_decisions = [LimitDecision(**d) for d in state["limit_decisions"]]
        self.evidence_list = [Evidence(**e) for e in state["evidence"]]
        self.approvals = list(state["approvals"])
        self.budget = BudgetAccount.for_contract(self.contract, self.clock)
        self.budget.restore(state.get("budget") or {})
        self.plan = list(state.get("plan") or [])

    def _ledger_head(self) -> str:
        """Digest of the run's latest evidence, or its genesis: the next item's `prev`."""
        if self.evidence_list:
            return self.evidence_list[-1].digest
        return ledger_genesis(self.contract_ref, self.run_id)

    def _invocation(self, kind: str, step: int, utility: Utility, inputs_map: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        """step, inputs and action digest of one invocation, recorded in its evidence source;
        plus `tokens` when the response reported usage, so a verifier can re-sum a tokens budget."""
        inputs = inputs_map.get(utility.id, {})
        out = {"step": step, "inputs": inputs, "action": self._action_digest(kind, step, utility, inputs)}
        last = self.invocations[-1] if self.invocations else None
        if last is not None and last.get("utility") == utility.id and "tokens" in last:
            out["tokens"] = last["tokens"]
        return out

    def _action_digest(self, kind: str, step: int, utility: Utility, inputs: Dict[str, Any]) -> str:
        """Digest of one exact proposed action: contract, run, step, utility and inputs."""
        return ir.digest(
            {
                "contract": self.contract_ref,
                "run": self.run_id,
                "step": step,
                "kind": kind,
                "utility": utility.id,
                "inputs": inputs,
            }
        )

    # ------------------------------------------------------------- entry points
    def execute_contract(
        self,
        initial_state: Dict[str, Any],
        server_url: Any = None,
        utility_inputs: Optional[Dict[str, Dict[str, Any]]] = None,
        response_transformer: Optional[Callable[[str, Any], Dict[str, Any]]] = None,
        max_steps: int = 5,
        headers: Optional[Dict[str, str]] = None,
        run_store: Optional[RunStore] = None,
        server_headers: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Result:
        """
        server_url: base URL of the real API, or (test-only) a dict of
                    {utility_id: callable(state) -> body} in-process executors.
        headers:    auth headers sourced externally; never recorded.
        server_headers: auth headers keyed by the exact server a non-HTTP Utility
                    declares (an MCP server); sent to that server only, never recorded.
        run_store:  where run state is persisted; required to resume after
                    waiting_for_approval.
        """
        self.world_state = dict(initial_state)
        self.budget = None  # a fresh run starts a fresh account
        self.plan = []
        return self._run(
            0, None, server_url, utility_inputs, response_transformer, max_steps, headers, run_store, server_headers
        )

    def resume(
        self,
        approval: Approval,
        run_store: RunStore,
        server_url: Any = None,
        utility_inputs: Optional[Dict[str, Dict[str, Any]]] = None,
        response_transformer: Optional[Callable[[str, Any], Dict[str, Any]]] = None,
        max_steps: int = 5,
        headers: Optional[Dict[str, str]] = None,
        server_headers: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Result:
        """Resume a run that stopped with waiting_for_approval (ABD).

        The approval must name this runtime's exact contract (id@digest) and
        the exact pending action digest the run reported. Anything else raises
        ApprovalBindingError before any I/O and leaves the run waiting. An
        approval is single-use: it is consumed and persisted before the action
        is sent, so a replay can never send it twice. The run re-observes before
        acting, because the world may have changed while it waited.
        """
        state = run_store.load(self.run_id)
        if state is None:
            raise ApprovalBindingError(f"no persisted run '{self.run_id}'")
        if state.get("status") != "waiting_for_approval" or not state.get("pending"):
            raise ApprovalBindingError(f"run '{self.run_id}' is not waiting for approval (status {state.get('status')})")
        if state["contract_ref"] != self.contract_ref:
            raise ApprovalBindingError("the contract differs from the one the run stopped under")
        if approval.contract != self.contract_ref:
            raise ApprovalBindingError("approval is bound to another contract")
        pending = state["pending"]
        if approval.action != pending["action"]:
            raise ApprovalBindingError("approval is bound to another action")

        if not isinstance(state.get("evidence"), list):
            raise ApprovalBindingError(f"run '{self.run_id}' has no evidence list; it cannot be resumed. Re-run the contract.")
        budget = state.get("budget")
        counters = [state.get("step")]
        if isinstance(budget, dict):
            counters += [budget[k] for k in ("calls", "spend", "elapsed_ms") if k in budget]
        elif budget is not None:
            counters.append(budget)
        for value in counters:
            if not isinstance(value, int) or isinstance(value, bool):
                raise ApprovalBindingError(
                    f"run '{self.run_id}' has a step or budget counter that is not an integer: {value!r}")
        for item in state["evidence"]:
            prov = item.get("provenance") if isinstance(item, dict) else None
            found = prov.get("evidence_format") if isinstance(prov, dict) else None
            if found != EVIDENCE_FORMAT:  # exact: the string the runtime writes, nothing coerced
                raise ApprovalBindingError(
                    f"run '{self.run_id}' was recorded in evidence format {found!r}; this runtime writes "
                    f"format {EVIDENCE_FORMAT!r} and will not mix them in one record. Re-run the contract.")
        self._restore(state)
        record = {**approval.model_dump(mode="json"), "digest": ir.digest(approval)}
        self.approvals.append(record)
        # The approval joins the ledger, so a pinned head covers it too.
        self.evidence_list.append(
            EvidenceBuilder.build(
                kind="approval",
                claim=record,
                source_utility=approval.utility,
                run_id=self.run_id,
                contract_id=self.contract.id,
                contract_ref=self.contract_ref,
                prev=self._ledger_head(),
            )
        )
        step = int(state["step"])

        if approval.decision != ApprovalDecision.APPROVED:
            reason = f"Approval denied by {approval.approver} for {pending['utility']}"
            run_store.save(self.run_id, self._snapshot("blocked", step, None))
            self._emit(RunErrorEvent(type=EventType.RUN_ERROR, message=reason, code="ApprovalDenied"))
            return self._finish(self._result("blocked", reason, failure=reason))

        # Consume before acting: at most once, even if this process dies mid-call.
        run_store.save(self.run_id, self._snapshot("resuming", step, None))
        return self._run(
            step,
            pending["action"],
            server_url,
            utility_inputs,
            response_transformer,
            max_steps,
            headers,
            run_store,
            server_headers,
        )

    # ---------------------------------------------------------------- the loop
    def _run(
        self,
        start_step: int,
        approved_action: Optional[str],
        server_url: Any,
        utility_inputs: Optional[Dict[str, Dict[str, Any]]],
        response_transformer: Optional[Callable[[str, Any], Dict[str, Any]]],
        max_steps: int,
        headers: Optional[Dict[str, str]],
        run_store: Optional[RunStore],
        server_headers: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Result:
        inputs_map = utility_inputs or {}
        executors = server_url if isinstance(server_url, dict) else None
        resolver = None if executors is not None else UtilityResolver(
            server_url, headers=headers, server_headers=server_headers
        )
        evaluator = LimitEvaluator(self.contract)
        step = start_step

        def persist(status: str, pending: Optional[Dict[str, Any]] = None) -> None:
            if self.budget is not None:
                self.budget.pause()  # fold active time in; approval waits are not charged
            if run_store is not None:
                run_store.save(self.run_id, self._snapshot(status, step, pending))

        self._emit(
            RunStartedEvent(
                type=EventType.RUN_STARTED,
                thread_id=self.thread_id,
                run_id=self.run_id,
                input=RunAgentInput(
                    thread_id=self.thread_id, run_id=self.run_id, messages=[], tools=[], context=[], forwarded_props={}
                ),
            )
        )

        reads = [u for u in self.contract.utilities if u.type == UtilityType.READ]
        mutations = [u for u in self.contract.utilities if u.type == UtilityType.MUTATION]
        observed_since_mutation = False
        last_observation: Optional[Dict[str, Any]] = None

        def run_utility(utility, kind, step):
            # Budget As Type: checked before the call, charged when attempted.
            self.budget.check(utility)
            self.budget.charge(utility)
            if executors is not None:
                def ex():
                    fn = executors.get(utility.id)
                    body = fn(self.world_state) if fn else self.world_state.copy()
                    return {"status_code": 200, "body": body}
                return self._invoke(utility, kind, step, ex, utility.transport.method, utility.transport.path)
            binding = resolver.resolve(utility)
            remaining = self.budget.remaining_seconds()
            if remaining is not None:
                binding.timeout = max(0.001, min(binding.timeout, remaining))
            return self._invoke(
                utility,
                kind,
                step,
                lambda: binding.execute(inputs_map.get(utility.id, {})),
                binding.method,
                binding.path,
                responses=binding.responses,
            )

        def authorize(utility: Utility, kind: str, step: int) -> Optional[Dict[str, Any]]:
            """Return None when the invocation may proceed, or the pending approval
            record when it must stop. Raises LimitViolationError on deny or UNPROVEN."""
            nonlocal approved_action
            decision = evaluator.evaluate(utility)
            if decision.effect == EFFECT_UNPROVEN:
                self.limit_decisions.append(decision)
                raise LimitViolationError(f"UNPROVEN: {decision.reason}; autonomous execution refused")
            if decision.effect == EFFECT_APPROVAL:
                action = self._action_digest(kind, step, utility, inputs_map.get(utility.id, {}))
                if approved_action is not None and approved_action == action:
                    approved_action = None  # single use
                    decision = LimitDecision(
                        effect=EFFECT_ALLOW,
                        utility=utility.id,
                        reason=f"Approved: approval bound to action {action}",
                        limit_id=decision.limit_id,
                    )
                else:
                    self.limit_decisions.append(decision)
                    return {
                        "contract": self.contract_ref,
                        "action": action,
                        "utility": utility.id,
                        "kind": kind,
                        "run": self.run_id,
                        "step": step,
                        "reason": decision.reason,
                    }
            self.limit_decisions.append(decision)
            if decision.effect != EFFECT_ALLOW:
                raise LimitViolationError(decision.reason)
            return None

        def propose(step: int) -> Utility:
            """Ask the planner for the next valid action. When the Limits permit
            no mutation, return the first one so authorize() blocks on the Limit
            that denies it: the deny, not the planner, ends the run."""
            unmet = tuple(
                (g.id, g.expression) for g in self.contract.goals if not self.evaluate_goal(self.world_state, g)
            )
            history = tuple(i["utility"] for i in self.invocations if i.get("type") == "mutation")
            menu = build_menu(self.contract, mutations, lambda u: evaluator.evaluate(u).effect, unmet, history)
            if not menu:
                return mutations[0]
            view = PlanView(
                contract_ref=self.contract_ref,
                step=step,
                state=json.loads(json.dumps(self.world_state)),
                unmet_goals=unmet,
                menu=menu,
                history=history,
            )
            proposal = self.planner.propose(view)
            record = {
                "step": step,
                "planner": getattr(self.planner, "name", type(self.planner).__name__),
                "unmet_goals": [g for g, _ in unmet],
                "menu": [c.summary() for c in menu],
                "choice": proposal.utility if proposal else None,
                "rationale": proposal.rationale if proposal else "",
            }
            record["digest"] = ir.digest({"contract": self.contract_ref, "run": self.run_id, **record})
            self.plan.append(record)
            if proposal is None:
                raise GoalUnsatisfiableError(f"Planner '{record['planner']}' proposed no action for unmet goals {record['unmet_goals']}")
            chosen = {c.utility.id: c.utility for c in menu}.get(proposal.utility)
            if chosen is None:
                raise PlannerError(f"Planner proposed '{proposal.utility}', which is not a permitted action; nothing was sent")
            return chosen

        def wait(pending: Dict[str, Any]) -> Result:
            persist("waiting_for_approval", pending)
            return self._finish(self._result("waiting_for_approval", pending["reason"], pending=pending))

        try:
            self._step("contract.validate", True)
            validate.check(self.contract)  # SACT: fail before any I/O
            unproven_goals = [g.id for g in self.contract.goals if goals.is_unproven(g.expression)]
            if unproven_goals:
                raise LimitViolationError(
                    f"UNPROVEN: goal(s) {', '.join(unproven_goals)} are marked unproven; autonomous execution refused")
            if self.budget is None:
                self.budget = BudgetAccount.for_contract(self.contract, self.clock)
            self.budget.start()
            self._step("contract.validate", False)

            for step in range(start_step, max_steps + 1):
                # Observe. Every READ Utility is observed, in declaration order, before the
                # Goals are judged: a Goal that spans two systems needs both. Each observation
                # is an invocation, authorized and budgeted like any other and recorded on the
                # ledger in order; the merged state is the claim of the last one.
                for reader in reads:
                    self._step("observation.authorize", True)
                    pending = authorize(reader, "observation", step)
                    self._step("observation.authorize", False)
                    if pending is not None:
                        return wait(pending)
                    self._step("observation.execute", True)
                    res = run_utility(reader, "observation", step)
                    body = res.get("body")
                    if response_transformer:
                        self.world_state.update(response_transformer(reader.id, body))
                    elif isinstance(body, dict):
                        self.world_state.update(body)
                    self.evidence_list.append(
                        EvidenceBuilder.build(
                            kind="state_observation",
                            claim=self.world_state.copy(),
                            source_utility=reader.id,
                            invocation=self._invocation("observation", step, reader, inputs_map),
                            run_id=self.run_id,
                            contract_id=self.contract.id,
                            contract_ref=self.contract_ref,
                            prev=self._ledger_head(),
                        )
                    )
                    observed_since_mutation = True
                    last_observation = {
                        "status": res.get("status_code"),
                        "schema": {
                            # Fail closed: no declared body schema means the assertion cannot be evaluated.
                            "valid": bool(
                                self.invocations[-1].get("response_valid", False)
                                and self.invocations[-1].get("response_schema_checked", False)
                            )
                        },
                        "utility": reader.id,
                        "evidence": self.evidence_list[-1].digest,
                    }
                    self._step("observation.execute", False)

                # Evaluate
                self._step("goal.evaluate", True)
                self._emit(StateSnapshotEvent(type=EventType.STATE_SNAPSHOT, snapshot=self.world_state))
                goals_true = all(self.evaluate_goal(self.world_state, g) for g in self.contract.goals)
                self._step("goal.evaluate", False)
                if goals_true:
                    # Evidence-Backed Completion: judged only on state re-observed
                    # after the last mutation, and only if the evidence policy holds.
                    if not observed_since_mutation or last_observation is None:
                        raise GoalUnsatisfiableError(
                            "Goals hold only on state that was not re-observed after the last mutation"
                        )
                    self._step("evidence.evaluate", True)
                    checks = self._check_evidence(self.world_state, last_observation)
                    self.evidence_list.append(
                        EvidenceBuilder.build(
                            kind="evidence_check",
                            # The response facts the assertions read travel with the
                            # check, so `gluless verify` can re-judge them offline.
                            claim={
                                "observation": last_observation["evidence"],
                                "response": last_observation,
                                "requirements": checks,
                            },
                            source_utility=last_observation["utility"],
                            run_id=self.run_id,
                            contract_id=self.contract.id,
                            contract_ref=self.contract_ref,
                            prev=self._ledger_head(),
                        )
                    )
                    self._step("evidence.evaluate", False)
                    unmet = [c["id"] for c in checks if not c["passed"]]
                    if unmet:
                        raise EvidencePolicyError(f"Goals hold but the evidence policy is unmet: {unmet}")
                    persist("satisfied")
                    return self._finish(self._result("satisfied", "All contract goals met with required evidence"))
                if step == max_steps:
                    break

                # Propose (the planner chooses from what the Limits permit)
                self._step("action.propose", True)
                if not mutations:
                    raise GoalUnsatisfiableError("No mutation utilities available to resolve unsatisfied goals.")
                proposed = propose(step)
                self._step("action.propose", False)

                # Authorize (deterministic; no mode overrides the decision)
                self._step("action.authorize", True)
                pending = authorize(proposed, "mutation", step)
                self._step("action.authorize", False)
                if pending is not None:
                    return wait(pending)

                # Execute
                if executors is not None and proposed.id not in executors:
                    raise RuntimeError(f"No executor registered for {proposed.id}")
                res = run_utility(proposed, "mutation", step)
                if executors is not None and isinstance(res.get("body"), dict):
                    self.world_state.update(res["body"])
                observed_since_mutation = False
                self.evidence_list.append(
                    EvidenceBuilder.build(
                        kind="mutation_action",
                        claim={"utility": proposed.id, "status_code": res.get("status_code"), "response": res.get("body")},
                        source_utility=proposed.id,
                        invocation=self._invocation("mutation", step, proposed, inputs_map),
                        run_id=self.run_id,
                        contract_id=self.contract.id,
                        contract_ref=self.contract_ref,
                        prev=self._ledger_head(),
                    )
                )

            raise GoalUnsatisfiableError("Max steps reached without goal satisfaction.")

        except (LimitViolationError, BudgetExceededError) as e:
            self._emit(RunErrorEvent(type=EventType.RUN_ERROR, message=str(e), code=e.__class__.__name__))
            persist("blocked")
            if executors is not None and isinstance(e, LimitViolationError):
                raise
            return self._finish(self._result("blocked", str(e), failure=str(e)))
        except Exception as e:  # noqa: BLE001 - every failure becomes a typed Result
            self._emit(RunErrorEvent(type=EventType.RUN_ERROR, message=str(e), code=e.__class__.__name__))
            persist("failed")
            return self._result("failed", f"Execution failed: {e}", failure=str(e))
