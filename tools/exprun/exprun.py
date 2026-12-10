"""exprun 命令行入口。

由 tools/cmd_table.json 的 exprun_* 指令调用时，参数是 tools/cmd.py 渲染的（没传的可选参数是 ''、
bool 是 true/false），先经 exprun.cli.from_cmd_table_argv 还原成 exprun 的写法再解析。
"""

import sys

import exprun.cli

if __name__ == "__main__":
    sys.exit(exprun.cli.run(exprun.cli.from_cmd_table_argv(sys.argv[1:]))[0])
