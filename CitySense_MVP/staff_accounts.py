import argparse
from getpass import getpass
from pathlib import Path

from citysense.db import Database
from citysense.staff_auth import ROLES, StaffAuth


def main():
    parser = argparse.ArgumentParser(description="管理 CitySense 本地市民和工作人员账号")
    parser.add_argument("--db", type=Path, help="服务器正在使用的 SQLite 路径")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("set", help="创建账号或重置角色与密码，并撤销已有会话")
    create.add_argument("username")
    create.add_argument("role", choices=ROLES)
    disable = commands.add_parser("disable", help="停用账号并撤销已有会话")
    disable.add_argument("username")
    commands.add_parser("list", help="查看账号、角色和状态")
    args = parser.parse_args()
    if args.command == "list":
        for row in StaffAuth(Database(args.db)).list_accounts():
            print(row["username"], row["role"], "启用" if row["active"] else "已停用")
        return
    if args.command == "disable":
        auth = StaffAuth(Database(args.db))
        if not auth.disable_account(args.username):
            parser.error("没有找到该账号。")
        print("账号已停用。")
        return
    password = getpass("密码（15 字符以上）: ")
    if password != getpass("重复密码: "):
        parser.error("两次密码不一致。")
    try:
        StaffAuth(Database(args.db)).set_account(args.username, args.role, password)
    except ValueError as exc:
        parser.error(str(exc))
    print("账号已保存。")


if __name__ == "__main__":
    main()
