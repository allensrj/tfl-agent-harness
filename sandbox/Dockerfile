# TFL CodeGen R 执行沙箱镜像（CR-03）
#
# 生成的 R 代码（含 LLM 输出，属不可信输入）在此容器中执行：
# 无网络、只读根文件系统、非 root、无宿主环境变量/凭据、资源限额。
#
# 构建：
#   docker build -t tfl-r-sandbox sandbox/
# 可复现性：
#   P3M_SNAPSHOT 固定 CRAN 快照日期（Posit Package Manager，Linux 二进制包），
#   构建使用下方 R 版本和 P3M 日期。renv.lock 仅留作部分包的历史版本参考，构建不读取它。

FROM rocker/r-ver:4.5.2

# CRAN 快照：改日期即换快照； noble = Ubuntu 24.04（rocker/r-ver:4.5.x 基底）
ARG P3M_SNAPSHOT=2026-01-26
ENV CRAN=https://packagemanager.posit.co/cran/__linux__/noble/${P3M_SNAPSHOT}

# 临床试验 TFL 常用包：
#   数据与变换：haven, dplyr, tidyr, tibble, stringr, purrr, forcats, lubridate
#   报表与图形：reporter, ggplot2
#   统计建模：survival, emmeans, broom
RUN install2.r --error --skipinstalled \
        reporter \
        haven \
        dplyr \
        tidyr \
        tibble \
        stringr \
        purrr \
        forcats \
        lubridate \
        survival \
        emmeans \
        broom \
        ggplot2 \
    && rm -rf /tmp/downloaded_packages

# 防御性默认：即使不以 --user 运行也不用 root
RUN useradd --create-home --uid 1000 rworker
USER rworker
WORKDIR /work

# 容器不内置任何业务文件与凭据；输入/脚本/输出全部运行时挂载
CMD ["Rscript", "--version"]
