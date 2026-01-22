"""通过调试端口接管 muhao/muhao2 打开的浏览器。

用法：
1. 先运行 muhao.py 或 muhao2.py，等待它打印调试端口（如 51234）
2. 在本文件 main() 函数中设置端口号
3. 运行本脚本连接到浏览器
"""

from __future__ import annotations
from socket import timeout
import time

from DrissionPage import Chromium, ChromiumOptions, ChromiumPage
from DrissionPage.common import Keys
import pyotp


def attach_by_port(port: int) -> tuple[Chromium, ChromiumPage]:
    """通过调试端口连接到已有浏览器实例。

    参数：
        port: 调试端口号
    返回：
        (browser, tab)
    """
    options = ChromiumOptions()
    address = f"127.0.0.1:{port}"

    # 优先使用 set_address（较新版本 DrissionPage）
    setter = getattr(options, "set_address", None)
    if callable(setter):
        setter(address)
    else:
        # 退回到其他端口设置方法
        for name in ("set_debug_port", "set_local_port", "set_remote_port"):
            fn = getattr(options, name, None)
            if callable(fn):
                fn(port)
                break
        else:
            if hasattr(options, "port"):
                setattr(options, "port", port)

    browser = Chromium(options)
    tab = browser.latest_tab
    return browser, tab

def get_2fa_code(secret: str) -> str:
    totp = pyotp.TOTP(secret)
    return totp.now()

def main() -> None:
    """连接到浏览器并执行操作。"""
    # 设置调试端口（从 muhao 日志中获取）
    DEBUG_PORT = 61511

    # 连接到浏览器
    browser, tab = attach_by_port(DEBUG_PORT)
    
    # # # 测试代理是否生效
    # tab.listen.start('api/proxy/') 
    # tab.ele('@text()=测试代理').click()
    # response = tab.listen.wait()
    # print(response.response.body)
    
    # # 进入到 Gemini 页面
    # login_tab = browser.new_tab('https://accounts.google.com/')
    # login_tab.ele("@type=email").input('trosieniltzschkc564@gmail.com')
    # login_tab.ele("@id=identifierNext").click()
    # login_tab.wait.load_start()
    # login_tab.ele("@type=password").input('jehozdujw4')
    # login_tab.ele("@id=passwordNext").click()
    # login_tab.wait.load_start()
    # tab.ele("@type=tel").input(get_2fa_code('f6iqaarps62quhcjqdnupwrr65jdtcaj'))
    # tab.ele("@id=totpNext").click()
    
    # # 申请学生优惠
    # tab.get("http://goo.gle/freepro")
    # eli_button = tab.ele("@aria-label=Verify eligibility")
    # eli_url = eli_button.attr("href")
    # print(eli_url)
    
    # 进行学生验证
    # tab.get('https://one.google.com/ai?utm_source=antigravity&utm_campaign=argon_limit_reached&pli=1&g1_landing_page=7')
    # tab.ele("@aria-label=Check your eligibility").click()
    # tab.wait.load_start()
    
    # eli_tab = browser.latest_tab
    # eli_tab.ele("@text()=Get student offer").click()
    # time.sleep(10)
    # add_card_button = eli_tab.ele("@text()=Add card")
    # if add_card_button:
    #     add_card_button.click()
    #     eli_tab.ele("@id=i5").input("4426010016853407")
    #     eli_tab.ele("@id=i10").input("1128")
    #     eli_tab.ele("@id=i15").input("819")
    #     eli_tab.ele("@id=i25").input("28211")
    #     time.sleep(8)
    #     save_card = eli_tab.ele("@id=id-154")
    #     save_card.click()
    #     time.sleep(10)
    #     eli_tab.ele("@text()=Subscribe").click()
    # else:
    #     eli_tab.ele("@text()=Continue").click()
    #     eli_tab.ele("@text()=Add card").click()
    #     eli_tab.ele("@id=i5").input("4426010016853407")
    #     eli_tab.ele("@id=i10").input("1128")
    #     eli_tab.ele("@id=i15").input("819")
    #     time.sleep(8)
    #     save_card = eli_tab.ele("@id=id-154")
    #     save_card.click()
    #     time.sleep(10)
    #     eli_tab.ele("@text()=Subscribe").click()
    
    tab.ele("@text()=Save card").click()
    
    
    # # oauth授权
    # oauth_tab = browser.new_tab('https://accounts.google.com/o/oauth2/v2/auth?client_id=1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com&redirect_uri=http%3A%2F%2Flocalhost%3A51081%2Foauth-callback&response_type=code&scope=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fcloud-platform+https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fuserinfo.email+https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fuserinfo.profile+https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fcclog+https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fexperimentsandconfigs&access_type=offline&prompt=consent&include_granted_scopes=true')
    # oauth_tab .ele("@text()=trosieniltzschkc564@gmail.com").click()
    # oauth_tab .ele("@type=tel").input(get_2fa_code('f6iqaarps62quhcjqdnupwrr65jdtcaj'))
    # oauth_tab .ele("@id=totpNext").click()
    # oauth_tab .ele("@id=submit_approve_access", timeout=15).click()
    
if __name__ == "__main__":
    main()
