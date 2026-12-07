# 私有题库夹具

假的私有题库目录，布局与线上 `data/private/`（私有仓库 GMyhf/cs101-private 的克隆）相同。
`tests/test_server.py` 用环境变量 `CS101_PRIVATE_DIR` 指到这里，
在没有私有数据的干净克隆（CI）上也能逐条钉住「私有题库只有 GMyhf 看得到」。
这里的题是编的，不是真私有题；真私有题一个字节都不能进本仓库。
