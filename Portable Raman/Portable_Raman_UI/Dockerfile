FROM pcl-ihub-ui:0.118.10-menu.2-meep.4892223
ARG BROKER_ID
USER root
COPY patch-ui.cjs /opt/portable-raman/patch-ui.cjs
RUN node /opt/portable-raman/patch-ui.cjs --install /app/apps/frontend/hub/.next "$BROKER_ID"
USER 1001:1001
