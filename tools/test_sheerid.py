#!/usr/bin/env python3
"""
SheerID URL 独立测试脚本

用法：
    python test_sheerid.py <sheerid_url>
    python test_sheerid.py  # 交互式输入

示例：
    python test_sheerid.py "https://services.sheerid.com/verify/67c8c14f5f17a83b745e3f82/?verificationId=6965b98d6ec7971841c81943"
"""

import json
import os
import sys
from pathlib import Path

from sheerid_verifier import SheerIDVerifier
from sync_ip_and_open_browser import load_env_file


def test_sheerid_url(url: str, *, api_key: str = "", debug: bool = True) -> None:
    """
    测试单个 SheerID URL 的验证流程

    Args:
        url: SheerID 验证 URL
        api_key: 1key.me API 密钥
        debug: 是否打印调试信息（默认开启）
    """
    print("=" * 70)
    print("SheerID URL 验证测试")
    print("=" * 70)
    print(f"URL: {url}")
    print(f"API Key: {'已设置' if api_key else '未设置（可能需要手动处理 captcha）'}")
    print(f"调试模式: {'开启' if debug else '关闭'}")
    print("=" * 70)
    print()

    # 创建验证器
    verifier = SheerIDVerifier(api_key=api_key, debug=debug)

    # 1. 提取 verification ID
    print("步骤 1：提取 verification ID...")
    verification_id = verifier.extract_verification_id(url)
    if not verification_id:
        print("❌ 失败：无法从 URL 提取 verification ID")
        print(f"   URL: {url}")
        return

    print(f"✅ 成功：{verification_id}")
    print()

    # 2. 验证 CSRF token
    print("步骤 2：检查 CSRF token...")
    csrf = verifier.get_csrf_token()
    if not csrf:
        print("❌ 失败：无法获取 CSRF token（请检查 https://batch.1key.me/ 是否可访问）")
        return
    print(f"✅ 获取并使用 token: {csrf[:30]}...")
    print()

    # 3. 执行验证
    print("步骤 3：执行验证（最多等待 8 分钟）...")
    print("-" * 70)
    success, result = verifier.verify_url(url, max_retries=160, poll_interval=3.0)
    print("-" * 70)
    print()

    # 4. 显示结果
    print("=" * 70)
    print("验证结果")
    print("=" * 70)

    if success:
        print("✅ 验证成功！")
        print()
        print("详细信息：")
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print("❌ 验证失败")
        print()
        print("错误信息：")
        if isinstance(result, dict):
            # 格式化显示错误详情
            error = result.get("error", "未知错误")
            print(f"  错误: {error}")

            if "message" in result:
                print(f"  消息: {result['message']}")

            if "currentStep" in result:
                print(f"  当前步骤: {result['currentStep']}")

            if "raw_text" in result:
                print(f"  原始响应预览: {result['raw_text'][:300]}...")

            if "raw_response" in result:
                print(f"  完整原始响应:\n{result['raw_response']}")

            if "all_lines_count" in result:
                print(f"  SSE 行数: {result['all_lines_count']}")

            # 显示完整 JSON（用于调试）
            print()
            print("完整响应 JSON：")
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(f"  {result}")

    print("=" * 70)


def main() -> None:
    """主函数"""
    # 加载环境变量
    load_env_file()

    api_key = os.environ.get("SHEERID_API_KEY", "")
    # 测试脚本默认开启调试（除非明确设置为 0）
    debug = os.environ.get("AUTO_DEBUG", "1").strip() != "0"

    # 获取 URL
    if len(sys.argv) > 1:
        # 从命令行参数获取
        url = sys.argv[1]
    else:
        # 交互式输入
        print("SheerID URL 验证测试工具")
        print()
        url = input("请输入 SheerID URL: ").strip()

    if not url:
        print("错误：URL 不能为空")
        print()
        print("用法：")
        print("  python test_sheerid.py <sheerid_url>")
        print()
        print("示例：")
        print('  python test_sheerid.py "https://services.sheerid.com/verify/.../?verificationId=..."')
        sys.exit(1)

    # 执行测试
    test_sheerid_url(url, api_key=api_key, debug=debug)


if __name__ == "__main__":
    main()
