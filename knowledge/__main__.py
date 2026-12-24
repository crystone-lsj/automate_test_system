import sys

if sys.argv[1:2] == ["changes"]:
    from .change_reader import main

    raise SystemExit(main(sys.argv[2:]))

if sys.argv[1:2] == ["context"]:
    from .context_builder import main

    raise SystemExit(main(sys.argv[2:]))

if sys.argv[1:2] == ["candidates"]:
    from .candidate_cases import main

    raise SystemExit(main(sys.argv[2:]))

from .prd_reader import main

raise SystemExit(main())
