import sys

if sys.argv[1:2] == ["prepare"]:
    from .prepare import main

    raise SystemExit(main(sys.argv[2:]))

if sys.argv[1:2] == ["history"]:
    from .history import main

    raise SystemExit(main(sys.argv[2:]))

if sys.argv[1:2] in (["changes"], ["impact"]):
    from .change_reader import main

    raise SystemExit(main((["--impact"] if sys.argv[1] == "impact" else []) + sys.argv[2:]))

if sys.argv[1:2] == ["context"]:
    from .context_builder import main

    raise SystemExit(main(sys.argv[2:]))

if sys.argv[1:2] == ["candidates"]:
    from .candidate_cases import main

    raise SystemExit(main(sys.argv[2:]))

from .prd_reader import main

raise SystemExit(main())
