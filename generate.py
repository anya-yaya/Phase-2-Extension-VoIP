"""CLI entry point and backwards-compatible generator imports."""
from voip.domain import (
    FIELDS,
    RoutingDecision,
    RandomStreams,
    iso_utc,
)
from voip.config import (
    ROOT,
    MODEL_PATH,
    DOCUMENTATION_NETWORKS,
    TEAMS,
    RELATIONSHIPS,
    OUTCOMES,
    RETRY_OUTCOMES,
    GRAPH_REVIEW_METRICS,
    GRAPH_REVIEW_GROUPS,
    EXTENSION_ROLES,
    load_json,
    clock_zone,
    session_target,
    outgoing_limit,
    verify_graph_review_ranges,
    media_options,
    verify_config,
    choose,
    combine,
    RunInputs,
)
from voip.population import (
    build_users,
    active,
    reporting_relation,
    hierarchy_weight,
    relationship_pools,
)
from voip.session import (
    duration_seconds,
    build_session,
    record,
)
from voip.scheduler import (
    category_open,
    traffic_weight,
    LineCalendar,
    SupportQueue,
    slots,
    candidate_slots,
    generate,
)
from voip.validation import (
    validate,
    graph_metrics,
    graph_review_result,
    report,
)
from voip.cli import (
    main,
)
from voip.publication import write_csv

if __name__ == "__main__":
    main()
