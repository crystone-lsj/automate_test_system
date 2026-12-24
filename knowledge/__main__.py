import sys

if sys.argv[1:2] == ["changes"]:
    from .change_reader import main

    raise SystemExit(main(sys.argv[2:]))

from .prd_reader import main

raise SystemExit(main())
