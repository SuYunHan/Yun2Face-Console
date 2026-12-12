# -*- coding: utf-8 -*-
"""账号密码登录（学校业务服务的 /login/<route> 路线）。

A 阶段修订（评审 2.1.3/2.1.5、§3-A.2/A.4）：
- Login.main(conf_path) 贯穿调用方实际使用的配置路径：读取、写回都用它，
  不再硬编码 './config.ini'；缺省（独立运行）按项目根解析。
- 头部/签名/信封/解码统一走 yun_http（固定 cipherKey 信封为登录路线既有形态，保留）。
- 失败返回 None（不再进程内 exit()），由调用方决定；输出对 token 等脱敏。
- 静态样本只证明客户端形态，不证明服务端仍接受固定 cipherKey 或本仓库密钥值（未线上验证）。
"""
import configparser
import json
import os
import random
import sys
import time
from dataclasses import replace

# 允许 `python tools/Login.py`（历史用法）与 `from tools.Login import Login` 两种入口
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import yun_http
from config_store import update_section
import requests
from yun_http import (
    BusinessException,
    DecodeException,
    HttpStatusException,
    YunClient,
    join_url,
    mask_secret,
)

try:  # 作为包导入时
    from .getUrl_Id import getschool_Url_Id, DEFAULT_CONF
except ImportError:  # 在 tools/ 目录下直接运行时
    from getUrl_Id import getschool_Url_Id, DEFAULT_CONF


class Login():

    def main(conf_path=None, transport=None, device_name=None, sys_edition=None,
             sys_version=None):
        """登录并返回 (token, DeviceId, DeviceName, uuid, sys_edition)。

        可选身份覆盖（给 main.py 的自动 token 续期用，语义与配置一致）：
          配置里写死了 → 用配置值；未写死但传了覆盖值 → 用覆盖值；都没有 → 交互询问。
        覆盖值只影响本次请求，不写回配置（"上次用过的身份"由调用方记住）。
        """
        path = conf_path or DEFAULT_CONF
        if not os.path.exists(path):
            print(f"配置文件不存在: {path}")
            return None

        conf = configparser.ConfigParser()
        conf.read(path, encoding='utf-8')

        if 'Login' not in conf.sections():
            conf.add_section('Login')
            conf.set('Login', 'username', '')
            conf.set('Login', 'password', '')
            update_section(path, "Login", {"username": "", "password": ""})

        if 'school_id' not in conf['Yun']:
            conf.set('Yun', 'school_id', '100')
            update_section(path, "Yun", {"school_id": "100"})

        # 读取ini配置（密码只在内存中使用，不打印）
        username = conf.get('Login', 'username') or input('未找到用户名，请输入用户名：')
        password = conf.get('Login', 'password') or input('未找到密码，请输入密码：')
        iniDeviceId = conf.get('User', 'device_id')
        iniDeviceName = conf.get('User', 'device_name')
        iniuuid = conf.get('User', 'uuid')
        iniSysedition = conf.get('User', 'sys_edition')
        schoolName = conf.get('Yun', 'school_name') or input("未找到学校名称，请输入学校名称：")
        conf.set('Yun', 'school_Name', schoolName)
        # 前置校验：没有学校名称就无法定位学校，直接停（避免先花掉目录重试的等待再报错）
        if not str(schoolName).strip():
            print("学校名称为空且未输入：请用 tools/getUrl_Id.py 确认学校全称后填入 "
                  "[Yun] school_name，或确认已配置 school_host/school_id")
            return None
        # 目录查询是非必需步骤：通过账号配置的出口节点/覆写代理查询，避免泄漏本机 IP；
        # 查询失败或返回空时，沿用配置里已有的 school_host/school_id。
        login_proxy = yun_http.profile_from_conf(conf).proxy
        try:
            url, scId = getschool_Url_Id(
                schoolName, conf_path=path, transport=transport, proxy=login_proxy
            )
        except (HttpStatusException, DecodeException, BusinessException, requests.RequestException) as e:
            print(f"学校目录查询失败（{e}），尝试沿用配置中的学校地址继续登录")
            url, scId = None, None
        if url and scId:
            conf.set('Yun', 'school_host', url)
            conf.set('Yun', 'school_id', str(scId))
            update_section(path, "Yun", {"school_id": scId, "school_host": url, "school_name": schoolName})
        else:
            fallback_host = conf.get('Yun', 'school_host', fallback='')
            fallback_id = conf.get('Yun', 'school_id', fallback='')
            if not fallback_host or not fallback_id:
                print("学校目录不可用，且配置中没有可用的 school_host/school_id："
                      "请先用 tools/getUrl_Id.py 查询并确认学校地址，勿猜端口或套用其他学校")
                return None
            print(f"本次未更新学校地址，沿用配置：{schoolName} "
                  f"(school_id={fallback_id}, school_host={fallback_host})")
        schoolid = conf.get('Yun', 'school_id')
        schoolHost = conf.get('Yun', 'school_host')

        # 不同学校不同，例如 appLoginHGD appLoginCHZU appLogin
        school_login_url = conf.get('Yun', "school_login_url")
        login_url = join_url(schoolHost, '/login/' + school_login_url)

        if username != conf.get('Login', 'username'):
            conf.set('Login', 'username', username)
            update_section(path, "Login", {"username": username})
        if password != conf.get('Login', 'password'):
            conf.set('Login', 'password', password)
            update_section(path, "Login", {"password": password})

        # 如果部分配置为空则随机生成
        if iniDeviceId != '':
            DeviceId = iniDeviceId
        else:
            DeviceId = str(random.randint(1000000000000000, 9999999999999999))
            conf.set('User', 'device_id', DeviceId)
            update_section(path, "User", {"device_id": DeviceId})
        uuid = iniuuid if iniuuid != '' else DeviceId

        if iniDeviceName != '':
            DeviceName = iniDeviceName
        elif str(device_name or '').strip():
            # 自动续期路径：用上次实际用过的身份，不做交互输入
            DeviceName = str(device_name).strip()
            print(f"DeviceName 未在配置中写死，沿用上次使用值：{DeviceName}")
        else:
            print('DeviceName为空 请输入希望使用的设备名\n留空则使用默认名')
            DeviceName = input() or 'Xiaomi'

        if iniSysedition != '':
            sys_edition = iniSysedition
        elif str(sys_version or '').strip():
            # sys_version 优先于 sys_edition（与 yun_http 头部语义一致）
            sys_edition = str(sys_version).strip()
            print(f"Sys_edition 未在配置中写死，沿用上次使用值：{sys_edition}")
        elif str(sys_edition or '').strip():
            sys_edition = str(sys_edition).strip()
            print(f"Sys_edition 未在配置中写死，沿用上次使用值：{sys_edition}")
        else:
            print('Sys_edition为空 请输入希望使用的系统版本\n留空则使用14')
            sys_edition = input() or '14'

        body = json.dumps({
            "password": password,
            "schoolId": schoolid,
            "userName": username,
            "type": "1",
        }, ensure_ascii=False)

        profile = yun_http.profile_from_conf(conf)
        # 评审 P2：登录请求的身份字段必须与实际使用的设备配置一致——
        # deviceId 用本次真正写回/沿用的 DeviceId（而不是配置里的旧 uuid），
        # sysVersion 反映本次实际输入的 sys_edition。
        login_sys_version = conf.get("User", "sys_version", fallback="") or sys_edition
        profile = replace(profile, token="", device_id=DeviceId,
                          device_name=DeviceName, sys_version=login_sys_version)
        client = YunClient(profile, base_url=schoolHost, transport=transport)
        try:
            result = client.post_json("/login/" + school_login_url, body,
                                      absolute_url=login_url, fixed_envelope=True)
        except HttpStatusException as e:
            # 登录失败不跨服务器重放密码（评审 §3-C），报告后交由调用方决定
            print(f"登录请求失败: {e}")
            return None
        except DecodeException as e:
            print(f"登录响应无法解码: {e}")
            return None

        if result.get('code') != 200 or 'data' not in result:
            print("登录失败:", result.get('msg', result))
            return None
        token = (result.get('data') or {}).get('token')
        if not token:
            print("登录响应缺少 token")
            return None

        print("登录成功，本次登录获得的token为：" + mask_secret(token)
              + "  本次使用的uuid为：" + mask_secret(uuid))
        print("!请注意! 使用脚本登录后会导致手机客户端登录失效\n请尽量减少手机登录次数，避免被识别为多设备登录代跑")
        return token, DeviceId, DeviceName, uuid, sys_edition
