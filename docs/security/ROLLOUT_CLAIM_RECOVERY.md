# Rollout claim recovery

Workers must present their exact persisted claim ID before starting real
execution. Completion and reconciliation retain the claim comparison and
never replay active work. After restart, committed approval checkpoints
and terminal states may have their dispatch metadata finalized. Outstanding
in-flight jobs or explicit reconciliation flags keep the operation uncertain,
even when the controller status is held. A newly claimed pending run is not
treated as abandoned. Running claims are not recovered from a time heuristic:
agent-side signed execution leases, remote outcome reconciliation and live
multi-controller acceptance remain required.
