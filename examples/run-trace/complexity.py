import ast, sys
for p in sys.argv[1:]:
    src = open(p).read(); t = ast.parse(src)
    stmts = sum(isinstance(n, ast.stmt) for n in ast.walk(t))
    funcs = sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in ast.walk(t))
    lines = src.splitlines()
    semis = sum(1 for n in ast.walk(t) if isinstance(n, ast.stmt)) and sum(l.count(";") for l in lines)
    multi = 0
    by_line = {}
    for n in ast.walk(t):
        if isinstance(n, ast.stmt): by_line[n.lineno] = by_line.get(n.lineno, 0) + 1
    multi = sum(1 for v in by_line.values() if v > 1)
    print("%s physical %d nonblank %d statements %d functions %d semicolon_chars %d lines_with_2+_stmts %d" % (p.split('/')[-1], len(lines), sum(1 for l in lines if l.strip()), stmts, funcs, semis, multi))
