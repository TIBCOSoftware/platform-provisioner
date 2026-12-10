/*
 * Copyright 2025 Cloud Software Group, Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

let ENV;
window.onload = function () {
  $(".is_loading").show();
  const envLoaded = loadData().then(res => {
    ENV = res;
    $(".is_loading").hide();
    hideFields();
    // Load deploy config after ENV is loaded
    loadDefaultDeployConfig();
  });
  // Runs helm server-side, so it is fetched in parallel and never delays the form pre-fill.
  Promise.all([loadTestTools(), envLoaded.catch(() => {})]).then(([installed]) => renderTestTools(installed));
  handleFieldsAction();

  initTab();
  loadCliSetting();
  loadGuiSetting();
  initAdvancedModeToggle();
};

async function loadData() {
  try {
    let response = await fetch('/get_env');
    let data = await response.json();
    initInputValue(data);

    // Update EAR file default hint with actual defaults from ENV
    const defaultBwceFile = data.BWCE_APP_FILE_NAME || 'rest-bwce-1.ear';
    const defaultFlogoFile = data.FLOGO_APP_FILE_NAME || 'rest-flogo-1.json';
    const defaultBw5ceFile = data.BW5CE_APP_FILE_NAME || 'bw5ce-dynamicheaders.ear';
    const hintElement = document.getElementById('TIBCOP_CLI_EAR_FILE_DEFAULT_HINT');
    if (hintElement) {
      hintElement.textContent = `Upload a file or leave empty to use default (BWCE: upload/${defaultBwceFile}, Flogo: upload/${defaultFlogoFile}, BW5CE: upload/${defaultBw5ceFile})`;
      // Remember the app-file hint so per-operation overrides can restore it
      hintElement.dataset.defaultHint = hintElement.textContent;
    }

    return data;
  } catch (error) {
    console.error("Error loading config:", error);
  }
}

async function loadCPAPI(url, data= "", method = 'GET') {
  try {
    const options = {
      method: method,
      headers: {
        'Content-Type': 'application/json'
      }
    }
    if (data && (method === 'POST' || method === 'PUT' || method === 'PATCH')) {
      options.body = JSON.stringify(data);
    }
    const response = await fetch('/cp_api?api_path=' + encodeURIComponent(url), options);
    return await response.json();
  } catch (error) {
    console.error("Error loading config:", error);
  }
}

async function handleFileUpload() {
  const fileInput = document.getElementById("app_file");
  if (!fileInput.value) return;

  const formData = new FormData();
  const file = fileInput.files[0];
  formData.append('file', file);

  return new Promise((resolve, reject) => {
    $.ajax({
      url: '/upload',
      type: 'POST',
      data: formData,
      contentType: false,
      processData: false,
      success: function (response) {
        resolve(response);
      },
      error: function (err) {
        reject(err);
      }
    });
  });
}

// Upload the activation license .zip (BW5 domain case). The server extracts the
// contained .bin to upload/license-file.bin, which the case turns into a k8s secret.
async function handleActivationFileUpload() {
  const fileInput = document.getElementById("TP_ACTIVATION_ZIP_FILE");
  if (!fileInput || !fileInput.value) return;

  const formData = new FormData();
  formData.append('file', fileInput.files[0]);

  return new Promise((resolve, reject) => {
    $.ajax({
      url: '/upload',
      type: 'POST',
      data: formData,
      contentType: false,
      processData: false,
      success: function (response) {
        resolve(response);
      },
      error: function (err) {
        reject(err);
      }
    });
  });
}

async function runGuiScript(currentElement) {
  const formElement = $(currentElement).closest('form');

  const additionalParams = {
    TP_AUTO_IS_CONFIG_O11Y: true,
    case: document.getElementById("guiAutoCase").value,
    HEADLESS: !document.getElementById("HEADLESS").checked,
    FORCE_RUN_AUTOMATION: document.getElementById("FORCE_RUN_AUTOMATION").checked,
    IS_CLEAN_REPORT: document.getElementById("IS_CLEAN_REPORT").checked,

    TP_AUTO_LOGIN_URL: document.getElementById("TP_AUTO_LOGIN_URL").value,
    DP_HOST_PREFIX: document.getElementById("DP_HOST_PREFIX").value,
    DP_USER_EMAIL: document.getElementById("DP_USER_EMAIL").value,
    DP_USER_PASSWORD: document.getElementById("DP_USER_PASSWORD").value,
    TP_AUTO_MAIL_URL: document.getElementById("TP_AUTO_MAIL_URL").value,
    TP_AUTO_K8S_DP_NAME: document.getElementById("TP_AUTO_K8S_DP_NAME").value,
    TP_AUTO_K8S_BMDP_NAME: document.getElementById("TP_AUTO_K8S_BMDP_NAME").value,
    TP_AUTO_KUBECONFIG: document.getElementById("TP_AUTO_KUBECONFIG").value,
    TP_AUTO_DATA_PLANE_O11Y_SYSTEM_CONFIG: document.getElementById("TP_AUTO_DATA_PLANE_O11Y_SYSTEM_CONFIG").checked,
    TP_AUTO_K8S_DP_SERVICE_ACCOUNT_CREATION_ADDITIONAL_SETTINGS: document.getElementById("TP_AUTO_K8S_DP_SERVICE_ACCOUNT_CREATION_ADDITIONAL_SETTINGS").value,
    BWCE_APP_NAME: document.getElementById("BWCE_APP_NAME").value,
    BW5CE_APP_NAME: document.getElementById("BW5CE_APP_NAME").value,
    FLOGO_APP_NAME: document.getElementById("FLOGO_APP_NAME").value,
    SPRINGBOOT_APP_NAME: document.getElementById("SPRINGBOOT_APP_NAME").value,
    GITHUB_TOKEN: document.getElementById("GITHUB_TOKEN").value,
    TP_BW5_CHART_REPO_USER_NAME: document.getElementById("TP_BW5_CHART_REPO_USER_NAME").value,
    TP_BW5_CHART_REPO_TOKEN: document.getElementById("TP_BW5_JFROG_TOKEN").value,
    TP_BMDP_IMAGE_TAG_EMS: document.getElementById("TP_BMDP_IMAGE_TAG_EMS").value,
    TP_BMDP_IMAGE_TAG_BW5EMSDM: document.getElementById("TP_BMDP_IMAGE_TAG_BW5EMSDM").value,
    TP_BMDP_IMAGE_TAG_BW5RVDM: document.getElementById("TP_BMDP_IMAGE_TAG_BW5RVDM").value,
    TP_BMDP_IMAGE_TAG_BW6DM: document.getElementById("TP_BMDP_IMAGE_TAG_BW6DM").value,
  };
  const file_response = await handleFileUpload();
  if (file_response) {
    const filename = file_response.filename;
    const filetype = file_response.filetype;
    if (filetype === "FLOGO") {
      additionalParams.TP_AUTO_FLOGO_APP_FILE_NAME = filename;
    } else if (filetype === "BWCE") {
      // In file server.py, API /upload, all .ear file is treated as BWCE file type
      additionalParams.TP_AUTO_BWCE_APP_FILE_NAME = filename;
      additionalParams.TP_AUTO_BW5CE_APP_FILE_NAME = filename;
    } else if (filetype === "SPRINGBOOT") {
      additionalParams.TP_AUTO_SPRINGBOOT_APP_FILE_NAME = filename;
    }
  }
  // Upload the activation license zip (BW5 domain case) so the case can build the
  // license secret from upload/license-file.bin. No param needed (fixed filename).
  await handleActivationFileUpload();
  const params = new URLSearchParams({ ...handleGuiSpecialCase(additionalParams) });
  runScript(`/run-gui-script?${params.toString()}`, formElement);
}

function getSelectedCapabilities() {
  const capabilities = [];
  if (document.getElementById("capability_bwce")?.checked) capabilities.push("BWCE");
  if (document.getElementById("capability_bw5ce")?.checked) capabilities.push("BW5CE");
  if (document.getElementById("capability_flogo")?.checked) capabilities.push("FLOGO");
  if (document.getElementById("capability_devhub")?.checked) capabilities.push("DEVHUB");
  return capabilities.join(",");
}

async function runCliScript(currentElement) {
  const formElement = $(currentElement).closest('form');

  // Handle EAR file upload if file is selected
  const earFileInput = document.getElementById("TIBCOP_CLI_EAR_FILE_UPLOAD");
  let earFilePath = document.getElementById("TIBCOP_CLI_EAR_FILE_PATH").value.trim();

  if (earFileInput && earFileInput.files && earFileInput.files.length > 0) {
    const file = earFileInput.files[0];
    const formData = new FormData();
    formData.append('file', file);

    try {
      const response = await fetch('/upload', {
        method: 'POST',
        body: formData
      });

      const result = await response.json();
      if (result.filename) {
        earFilePath = `upload/${result.filename}`;
        document.getElementById("TIBCOP_CLI_EAR_FILE_PATH").value = earFilePath;
        console.log(`File uploaded: ${earFilePath}`);
      } else {
        alert('File upload failed: ' + (result.message || 'Unknown error'));
        return;
      }
    } catch (error) {
      alert('File upload error: ' + error.message);
      return;
    }
  }

  // If no file uploaded and path is empty, use default from ENV. Spring Boot takes no file:
  // the server resolves the pipeline's sample jar (upload/ copy or release asset).
  if (!earFilePath && document.getElementById("cliAutoCase").value !== "springboot-build-and-deploy") {
    // Determine which default file to use based on selected case
    const selectedCase = document.getElementById("cliAutoCase").value;
    const isFlogoCase = selectedCase.includes('flogo');
    const isBw5ceCase = selectedCase.includes('bw5ce');

    const defaultFile = isFlogoCase
      ? (ENV?.FLOGO_APP_FILE_NAME || 'rest-flogo-1.json')
      : isBw5ceCase
        ? (ENV?.BW5CE_APP_FILE_NAME || 'bw5ce-dynamicHeaders.ear')
        : (ENV?.BWCE_APP_FILE_NAME || 'rest-bwce-1.ear');
    earFilePath = `upload/${defaultFile}`;
  }

  // Handle deploy config - save textarea content to bwce-payload.json or flogo-payload.json
  const deployConfigTextarea = document.getElementById("TIBCOP_CLI_DEPLOY_CONFIG_FILE");
  const selectedCase = document.getElementById("cliAutoCase").value;

  // Determine which payload file to save based on selected case
  const isBwceOperation = selectedCase === 'bwce:deploy-app' || selectedCase === 'bwce-build-and-deploy';
  const isFlogoOperation = selectedCase === 'flogo:deploy-app' || selectedCase === 'flogo-build-and-deploy';
  const isBw5ceOperation = selectedCase === 'bw5ce:deploy-app' || selectedCase === 'bw5ce-build-and-deploy';

  // Only save when running deploy operations
  if (deployConfigTextarea && deployConfigTextarea.value.trim() && (isBwceOperation || isFlogoOperation || isBw5ceOperation)) {
    try {
      // Validate JSON
      JSON.parse(deployConfigTextarea.value);

      // Show saving message
      const outputElement = formElement.find('.output')[0];
      const payloadType = isBwceOperation ? 'bwce' : (isFlogoOperation ? 'flogo' : 'bw5ce');
      const payloadFile = `upload/${payloadType}-payload.json`;
      outputElement.innerHTML = `[INFO] Saving deploy config to ${payloadFile}...\n`;

      // Save to appropriate payload file
      const endpoint = isBwceOperation ? '/save-bwce-payload' : (isFlogoOperation ? '/save-flogo-payload' : '/save-bw5ce-payload');
      const response = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ config: deployConfigTextarea.value })
      });

      const result = await response.json();
      if (!result.success) {
        alert('Failed to save deploy config: ' + (result.message || 'Unknown error'));
        return;
      }
      console.log(`Deploy config saved to ${payloadFile}`);
      outputElement.innerHTML += "[SUCCESS] Deploy config saved successfully\n\n";
    } catch (error) {
      alert('Invalid JSON in Deploy Config File: ' + error.message);
      return;
    }
  }

  const additionalParams = {
    TP_AUTO_IS_CONFIG_O11Y: true,
    case: document.getElementById("cliAutoCase").value,

    TIBCOP_CLI_CPURL: document.getElementById("TIBCOP_CLI_CPURL").value,
    TIBCOP_CLI_OAUTH_TOKEN: document.getElementById("TIBCOP_CLI_OAUTH_TOKEN").value,
    TIBCOP_CLI_DP_NAME: document.getElementById("TIBCOP_CLI_DP_NAME").value,
    TIBCOP_CLI_CAPABILITY_ID: document.getElementById("TIBCOP_CLI_CAPABILITY_ID").value,
    TIBCOP_CLI_APP_ID: document.getElementById("TIBCOP_CLI_APP_ID").value,
    TIBCOP_CLI_APP_NAME: document.getElementById("TIBCOP_CLI_APP_NAME").value,
    TIBCOP_CLI_STORAGE_RESOURCE_ID: document.getElementById("TIBCOP_CLI_STORAGE_RESOURCE_ID").value,
    TIBCOP_CLI_INGRESS_RESOURCE_ID: document.getElementById("TIBCOP_CLI_INGRESS_RESOURCE_ID").value,
    TIBCOP_CLI_MSG_DATA_RESOURCE_ID: document.getElementById("TIBCOP_CLI_MSG_DATA_RESOURCE_ID").value,
    TIBCOP_CLI_LOG_DATA_RESOURCE_ID: document.getElementById("TIBCOP_CLI_LOG_DATA_RESOURCE_ID").value,
    TIBCOP_CLI_EMS_NAME: document.getElementById("TIBCOP_CLI_EMS_NAME").value,
    TIBCOP_CLI_EMS_SIZING: document.getElementById("TIBCOP_CLI_EMS_SIZING").value,
    TIBCOP_CLI_EMS_USE: document.getElementById("TIBCOP_CLI_EMS_USE").value,
    TIBCOP_CLI_DEVHUB_NAME: document.getElementById("TIBCOP_CLI_DEVHUB_NAME").value,
    TIBCOP_CLI_K8S_SECRET: document.getElementById("TIBCOP_CLI_K8S_SECRET").value,
    TIBCOP_CLI_RESOURCE_NAME: document.getElementById("TIBCOP_CLI_RESOURCE_NAME").value,
    TIBCOP_CLI_STORAGE_CLASS_NAME: document.getElementById("TIBCOP_CLI_STORAGE_CLASS_NAME").value,
    TIBCOP_CLI_INGRESS_CLASS_NAME: document.getElementById("TIBCOP_CLI_INGRESS_CLASS_NAME").value,
    TIBCOP_CLI_INGRESS_CONTROLLER: document.getElementById("TIBCOP_CLI_INGRESS_CONTROLLER").value,
    TIBCOP_CLI_FQDN: document.getElementById("TIBCOP_CLI_FQDN").value,
    TIBCOP_CLI_RESOURCE_INSTANCE_ID: document.getElementById("TIBCOP_CLI_RESOURCE_INSTANCE_ID").value,
    TIBCOP_CLI_EAR_FILE_PATH: earFilePath || '',
    TIBCOP_CLI_DEPLOY_CONFIG_FILE: isFlogoOperation ? 'upload/flogo-payload.json' : (isBw5ceOperation ? 'upload/bw5ce-payload.json' : 'upload/bwce-payload.json'),  // Use appropriate payload file
    TIBCOP_CLI_BWCE_VERSION: document.getElementById("TIBCOP_CLI_BWCE_VERSION").value,
    TIBCOP_CLI_FLOGO_VERSION: document.getElementById("TIBCOP_CLI_FLOGO_VERSION").value,
    TIBCOP_CLI_BASE_IMAGE_TAG: document.getElementById("TIBCOP_CLI_BASE_IMAGE_TAG").value,
    TIBCOP_CLI_OTHER_ARGS: document.getElementById("TIBCOP_CLI_OTHER_ARGS").value,
    TIBCOP_CLI_CAPABILITIES: getSelectedCapabilities(),
  };

  const params = new URLSearchParams({ ...handleCliSpecialCase(additionalParams) });
  runScript(`/run-cli-script?${params.toString()}`, formElement);
}

function runScript(apiUrl, formElement) {
  const outputElement = formElement.find('.output')[0];
  const preElement = formElement.find('.logs')[0];

  outputElement.innerHTML = "Running script...\n";
  const runButton = formElement.find('.runBtn')[0];
  const stopButton = formElement.find('.stopBtn')[0];

  runButton.disabled = true;
  stopButton.disabled = false;
  toggleProgress(formElement, true);  // Show progress indicator

  fetch(apiUrl)
    .then(response => {
      window.currentJobId = response.headers.get("one_click_job_id");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      function readStream() {
        reader.read().then(({ done, value }) => {
          if (done) {
            Prism.highlightElement(outputElement);
            runButton.disabled = false;
            stopButton.disabled = true;
            toggleProgress(formElement, false);  // Hide progress indicator
            return
          }
          outputElement.innerHTML += decoder.decode(value, { stream: true });

          setTimeout(() => {
            Prism.highlightElement(outputElement);
            preElement.scrollTop = preElement.scrollHeight;
          }, 50);
          readStream();  // Continue reading
        });
      }
      readStream();
    })
    .catch(error => {
      console.error('Error:', error);
      toggleProgress(formElement, false);  // Hide progress indicator on error
    });
}

function stopScript(currentElement) {
  const formElement = $(currentElement).closest('form');

  const outputElement = formElement.find('.output')[0];
  const preElement = formElement.find('.logs')[0];
  const runButton = formElement.find('.runBtn')[0];
  const stopButton = formElement.find('.stopBtn')[0];

  fetch('/stop-script' + (window.currentJobId ? `?jobId=${window.currentJobId}` : ""))
    .then(response => response.json())
    .then(data => {
      outputElement.innerHTML += `\n[INFO] ${data.message}\n`;
      preElement.scrollTop = preElement.scrollHeight;

      runButton.disabled = false;
      stopButton.disabled = true;
      toggleProgress(formElement, false);  // Hide progress indicator
    })
    .catch(error => {
      console.error('Error stopping script:', error);
      outputElement.innerHTML += `\n[ERROR] Failed to stop script: ${error.message}\n`;
      preElement.scrollTop = preElement.scrollHeight;

      runButton.disabled = false;
      stopButton.disabled = true;
      toggleProgress(formElement, false);  // Hide progress indicator
    });
}

function handleGuiSpecialCase(params) {
  const provisionCaseMapping = {
    "provision_as": "TP_AUTO_IS_PROVISION_AS",
    "provision_bwce": "TP_AUTO_IS_PROVISION_BWCE",
    "provision_bw5ce": "TP_AUTO_IS_PROVISION_BW5CE",
    "provision_ems": "TP_AUTO_IS_PROVISION_EMS",
    "provision_flogo": "TP_AUTO_IS_PROVISION_FLOGO",
    "provision_pulsar": "TP_AUTO_IS_PROVISION_PULSAR",
    "provision_tibcohub": "TP_AUTO_IS_PROVISION_TIBCOHUB",
    "provision_infra_mcp_server": "TP_AUTO_IS_PROVISION_INFRA_MCP_SERVER",
    "provision_springboot": "TP_AUTO_IS_PROVISION_SPRINGBOOT"
  };

  if (provisionCaseMapping[params.case]) {
    params[provisionCaseMapping[params.case]] = true;
    params.case = "case.k8s_provision_capability";
  }

  const createCaseMapping = {
    "case.k8s_create_and_start_bwce_app": "bwce",
    "case.k8s_create_and_start_bw5ce_app": "bw5ce",
  };
  // above two cases use same case file
  if (createCaseMapping[params.case]) {
    params.CAPABILITY = createCaseMapping[params.case];
    params.case = "case.k8s_create_and_start_bwce_app";
  }

  const deleteCaseMapping = {
    "delete_bwce_app": "bwce",
    "delete_bw5ce_app": "bw5ce",
    "delete_flogo_app": "flogo",
    "delete_springboot_app": "sb",
  };

  if (deleteCaseMapping[params.case]) {
    params.CAPABILITY = deleteCaseMapping[params.case];
    params.case = "case.k8s_delete_app";
  }

  // MCP Hub: set the flag so the case script knows it's explicitly requested
  if (params.case === "case.k8s_deploy_mcp_hub") {
    params.TP_AI_ENABLE_MCP_HUB = "true";
  }

  return params;
}

function handleCliSpecialCase(params) {
  const prefix = "tplatform:provision-capability"
  if (params.case.startsWith(prefix)) {
    params.CAPABILITY = params.case.split(prefix + ":")[1];
    params.case = prefix;
  }
  return params;
}

// PCP-28817: GUI Automation cases ("· CLI ✓" in the dropdown) that a CLI Commands case does
// 100% the same. dpField is the GUI input whose Data Plane name the CLI case needs; appNameField
// (delete cases) the GUI input whose app name goes into the CLI App Name field.
// Delete BW6 / BW5 / Flogo App are not here: tibcop deletes by app id, so they cannot run in
// one click. Spring Boot deletes by name through the SB public API.
const GUI_TO_CLI = {
  "case.k8s_create_dp": {cliCase: "tplatform:register-k8s-dataplane", dpField: "TP_AUTO_K8S_DP_NAME"},
  "provision_bwce": {cliCase: "provision-capability", capability: "BWCE", dpField: "TP_AUTO_K8S_DP_NAME"},
  "provision_bw5ce": {cliCase: "provision-capability", capability: "BW5CE", dpField: "TP_AUTO_K8S_DP_NAME"},
  "provision_flogo": {cliCase: "provision-capability", capability: "FLOGO", dpField: "TP_AUTO_K8S_DP_NAME"},
  "provision_as": {cliCase: "provision-capability", capability: "ACTIVESPACES", dpField: "TP_AUTO_K8S_DP_NAME"},
  "provision_ems": {cliCase: "provision-capability", capability: "EMS", dpField: "TP_AUTO_K8S_DP_NAME"},
  "provision_tibcohub": {cliCase: "provision-capability", capability: "TIBCOHUB", dpField: "TP_AUTO_K8S_DP_NAME"},
  "provision_springboot": {cliCase: "provision-capability", capability: "SPRINGBOOT", dpField: "TP_AUTO_K8S_DP_NAME"},
  "case.k8s_create_and_start_bwce_app": {cliCase: "bwce-build-and-deploy", dpField: "TP_AUTO_K8S_DP_NAME"},
  "case.k8s_create_and_start_bw5ce_app": {cliCase: "bw5ce-build-and-deploy", dpField: "TP_AUTO_K8S_DP_NAME"},
  "case.k8s_create_and_start_flogo_app": {cliCase: "flogo-build-and-deploy", dpField: "TP_AUTO_K8S_DP_NAME"},
  "case.k8s_create_and_start_springboot_app": {cliCase: "springboot-build-and-deploy", dpField: "TP_AUTO_K8S_DP_NAME"},
  "delete_springboot_app": {cliCase: "springboot-delete-app", dpField: "TP_AUTO_K8S_DP_NAME", appNameField: "SPRINGBOOT_APP_NAME"},
  "case.k8s_delete_dp": {cliCase: "tplatform:unregister-dataplane", dpField: "TP_AUTO_K8S_DP_NAME"},
  "case.bmdp_delete_dp": {cliCase: "tplatform:unregister-dataplane", dpField: "TP_AUTO_K8S_BMDP_NAME"},
  "case.bmdp_config_dp_o11y": {cliCase: "create-o11y-resources", dpField: "TP_AUTO_K8S_BMDP_NAME"},
};

function cliCommandText(mapping) {
  const cliOption = document.querySelector(`#cliAutoCase option[value="${mapping.cliCase}"]`);
  let text = cliOption ? cliOption.textContent.trim() : mapping.cliCase;
  if (mapping.capability) {
    const capOption = document.querySelector(`#TIBCOP_CLI_CAPABILITY_ID option[value="${mapping.capability}"]`);
    text += ` → ${capOption ? capOption.textContent.trim() : mapping.capability}`;
  }
  return text;
}

function updateCliRecommendHint(guiCase) {
  const mapping = GUI_TO_CLI[guiCase];
  const hint = document.getElementById("cli-recommend-hint");
  if (!hint) {
    return;
  }
  hint.hidden = !mapping;
  if (mapping) {
    document.getElementById("cli-recommend-command").textContent = cliCommandText(mapping);
  }
}

// Switch to CLI Commands, select the matching case (and capability), carry the Data Plane name
// over, and run it. Without a CP URL / OAuth token the CLI run cannot work, so stop on the
// prefilled form and say what is missing instead of running.
// The deploy payload each build-and-deploy case saves, and the GUI field holding its app name.
const RECOMMEND_PAYLOAD_KIND = {
  "bwce-build-and-deploy": "bwce", "bw5ce-build-and-deploy": "bw5ce", "flogo-build-and-deploy": "flogo",
};
const RECOMMEND_APP_NAME_FIELD = {
  "bwce-build-and-deploy": "BWCE_APP_NAME", "bw5ce-build-and-deploy": "BW5CE_APP_NAME",
  "flogo-build-and-deploy": "FLOGO_APP_NAME", "springboot-build-and-deploy": "SPRINGBOOT_APP_NAME",
};
let recommendedCliRunning = false;

async function runRecommendedCli(guiCase) {
  const mapping = GUI_TO_CLI[guiCase];
  if (!mapping) {
    return false;
  }
  const runBtn = document.querySelector("#tab2 .runBtn");
  // One run at a time: a second click (or a click while a CLI run streams) would start a
  // second provision / unregister and take over the Stop button.
  if (recommendedCliRunning || runBtn.disabled) {
    alert("A CLI command is already running. Wait for it to finish.");
    return false;
  }
  recommendedCliRunning = true;
  const hintButton = document.getElementById("cli-recommend-run");
  hintButton.disabled = true;
  // Freeze the CLI controls while the hand-off prepares (payload load, field copy): a manual
  // Run Command or a case change in that window would start a second run or run another
  // command (e.g. unregister) with this hand-off's inputs.
  const cliCase = document.getElementById("cliAutoCase");
  const frozen = [runBtn, cliCase, document.getElementById("TIBCOP_CLI_CAPABILITY_ID")];
  frozen.forEach((el) => { el.disabled = true; });
  const unfreeze = () => frozen.forEach((el) => { el.disabled = false; });
  let handedOver = false;
  try {
    window.location.hash = "tab2";
    activateTab("tab2");
    cliCase.value = mapping.cliCase;
    cliCase.dispatchEvent(new Event("change", {bubbles: true}));
    if (mapping.capability) {
      const capability = document.getElementById("TIBCOP_CLI_CAPABILITY_ID");
      capability.value = mapping.capability;
      capability.dispatchEvent(new Event("change", {bubbles: true}));
    }
    // Carry the GUI inputs over and leave nothing from an earlier CLI run behind: the Data
    // Plane name is always overwritten (empty stops below instead of reusing a stale one),
    // resource-id overrides and Other Args are cleared (the CLI then resolves this Data
    // Plane's own resources), and the app file is the GUI's upload or the default. The CP URL
    // and token stay.
    document.getElementById("TIBCOP_CLI_DP_NAME").value = (document.getElementById(mapping.dpField)?.value || "").trim();
    ["TIBCOP_CLI_STORAGE_RESOURCE_ID", "TIBCOP_CLI_INGRESS_RESOURCE_ID", "TIBCOP_CLI_MSG_DATA_RESOURCE_ID",
     "TIBCOP_CLI_LOG_DATA_RESOURCE_ID", "TIBCOP_CLI_DEVHUB_NAME", "TIBCOP_CLI_K8S_SECRET", "TIBCOP_CLI_OTHER_ARGS",
     "TIBCOP_CLI_EAR_FILE_PATH",
     // EMS server name / sizing / use take precedence over the defaults GUI Automation uses
     // (TP_AUTO_EMS_CAPABILITY_*); empty lets the server apply those same defaults.
     "TIBCOP_CLI_EMS_NAME", "TIBCOP_CLI_EMS_SIZING", "TIBCOP_CLI_EMS_USE"].forEach((id) => {
      const field = document.getElementById(id);
      if (field) {
        field.value = "";
      }
    });
    const cliFile = document.getElementById("TIBCOP_CLI_EAR_FILE_UPLOAD");
    cliFile.value = "";
    if (mapping.appNameField) {
      document.getElementById("TIBCOP_CLI_APP_NAME").value = (document.getElementById(mapping.appNameField)?.value || "").trim();
    }
    const guiFile = document.getElementById("app_file");
    const guiHasFile = Boolean(RECOMMEND_APP_NAME_FIELD[mapping.cliCase] && guiFile?.files?.length);
    const appName = (document.getElementById(RECOMMEND_APP_NAME_FIELD[mapping.cliCase])?.value || "").trim();
    if (mapping.cliCase === "springboot-build-and-deploy"
        && (guiHasFile || (appName && ENV?.SPRINGBOOT_APP_NAME && appName !== ENV.SPRINGBOOT_APP_NAME))) {
      alert(`The CLI deploys the bundled Spring Boot sample app ('${ENV?.SPRINGBOOT_APP_NAME}') only. `
            + "Use GUI Automation for your own jar or app name.");
      return false;
    }
    if (guiHasFile) {
      cliFile.files = guiFile.files;
    }
    const payloadKind = RECOMMEND_PAYLOAD_KIND[mapping.cliCase];
    if (payloadKind) {
      // The case change starts this load without waiting; runCliScript saves the textarea, so
      // it must hold this case's payload (not the previous one) before running.
      if (!await loadPayloadConfig(payloadKind)) {
        alert(`Could not load the ${payloadKind} deploy payload; nothing was run.`);
        return false;
      }
      const textarea = document.getElementById("TIBCOP_CLI_DEPLOY_CONFIG_FILE");
      try {
        const payload = JSON.parse(textarea.value);
        if (appName) {
          payload.appName = appName;
        }
        // "Create And Start" starts the app: a saved payload may still say replicas 0.
        if (!(Number(payload.replicas) > 0)) {
          payload.replicas = 1;
        }
        textarea.value = JSON.stringify(payload, null, 2);
      } catch (e) {
        alert(`The ${payloadKind} deploy payload is not valid JSON: ${e.message}`);
        return false;
      }
    }
    const required = [["TIBCOP_CLI_CPURL", "CP URL"], ["TIBCOP_CLI_OAUTH_TOKEN", "OAuth Token"], ["TIBCOP_CLI_DP_NAME", "Data Plane Name"]];
    if (mapping.appNameField) {
      required.push(["TIBCOP_CLI_APP_NAME", "App Name"]);
    }
    const missing = required
      .filter(([id]) => !(document.getElementById(id)?.value || "").trim())
      .map(([, label]) => label);
    if (missing.length) {
      alert(`Fill in ${missing.join(", ")} on the CLI Commands tab, then click Run Command.`);
      return false;
    }
    if (cliCase.value !== mapping.cliCase
        || (mapping.capability && document.getElementById("TIBCOP_CLI_CAPABILITY_ID").value !== mapping.capability)) {
      alert("The CLI case changed while preparing; nothing was run.");
      return false;
    }
    // runCliScript takes the controls over from here (it disables Run while streaming), so
    // the finally below must not touch them again.
    unfreeze();
    handedOver = true;
    await runCliScript(runBtn);
    return true;
  } finally {
    if (!handedOver) {
      unfreeze();
    }
    recommendedCliRunning = false;
    hintButton.disabled = false;
  }
}

function handleFieldsAction() {
  $("#guiAutoCase").on("change", function (e) {
    updateCliRecommendHint(e.target.value);
  });
  $("#cli-recommend-run").on("click", function () {
    runRecommendedCli(document.getElementById("guiAutoCase").value);
  });

  $("#guiAutoCase").on("change", function (e) {
    const selectedValue = e.target.value;
    let fieldsSelector = [];
    // hide all optional fields, then show required fields for a selected case
    hideFields();
    toggleField(['.TP_AUTO_LOGIN_URL', '.TP_AUTO_K8S_DP_NAME'], true);
    switch (selectedValue) {
      case "page_env":
        fieldsSelector = [
          ".TP_AUTO_ADMIN_URL",
          ".CP_ADMIN_EMAIL",
          ".CP_ADMIN_PASSWORD",
          ".TP_AUTO_MAIL_URL",
        ];
        toggleField(fieldsSelector, true);
        toggleField(['.TP_AUTO_K8S_DP_NAME'], false);
        break;
      case "page_setting":
        fieldsSelector = [
          ".TP_AUTO_TOKEN_NAME",
        ];
        toggleField(fieldsSelector, true);
        toggleField(['.TP_AUTO_K8S_DP_NAME'], false);
        break;
      case "page_auth":
        fieldsSelector = [
          ".TP_AUTO_ADMIN_URL",
          ".CP_ADMIN_EMAIL",
          ".CP_ADMIN_PASSWORD",
          ".DP_HOST_PREFIX",
          ".TP_AUTO_MAIL_URL",
        ];
        toggleField(fieldsSelector, true);
        toggleField(['.TP_AUTO_LOGIN_URL', '.TP_AUTO_K8S_DP_NAME'], false);
        break;
      case "page_o11y":
        fieldsSelector = [
          ".TP_AUTO_K8S_BMDP_NAME",
        ];
        toggleField(fieldsSelector, true);
        break;
      case "case.create_global_config":
        toggleField([".TP_AUTO_DATA_PLANE_O11Y_SYSTEM_CONFIG"], true);
        toggleField(['.TP_AUTO_K8S_DP_NAME'], false);
        break;
      case "case.k8s_config_dp_o11y":
        toggleField([".TP_AUTO_DATA_PLANE_O11Y_SYSTEM_CONFIG"], true);
        break;
      case "case.k8s_create_dp":
        toggleField([".TP_AUTO_K8S_DP_SERVICE_ACCOUNT_CREATION_ADDITIONAL_SETTINGS"], true);
        break;
      case "case.k8s_create_and_start_bwce_app":
        toggleField([".BWCE_APP_NAME"], true);
        toggleField([".app_file"], true);
        cleanAppFileInput();
        break;
      case "case.k8s_create_and_start_bw5ce_app":
        toggleField([".BW5CE_APP_NAME"], true);
        toggleField([".app_file"], true);
        cleanAppFileInput();
        break;
      case "case.k8s_create_and_start_flogo_app":
        toggleField([".FLOGO_APP_NAME"], true);
        toggleField([".app_file"], true);
        cleanAppFileInput();
        break;
      case "case.k8s_create_and_start_springboot_app":
        toggleField([".SPRINGBOOT_APP_NAME"], true);
        toggleField([".GITHUB_TOKEN"], true);
        toggleField([".app_file"], true);
        cleanAppFileInput();
        break;
      case "delete_bwce_app":
        toggleField([".BWCE_APP_NAME"], true);
        break;
      case "delete_bw5ce_app":
        toggleField([".BW5CE_APP_NAME"], true);
        break;
      case "delete_flogo_app":
        toggleField([".FLOGO_APP_NAME"], true);
        break;
      case "delete_springboot_app":
        toggleField([".SPRINGBOOT_APP_NAME"], true);
        break;
      case "case.bmdp_create_dp":
        toggleField([".TP_AUTO_K8S_BMDP_NAME", ".TP_AUTO_K8S_DP_SERVICE_ACCOUNT_CREATION_ADDITIONAL_SETTINGS"], true);
        toggleField([".TP_AUTO_K8S_DP_NAME"], false);
        break;
      case "case.bmdp_delete_dp":
        toggleField([".TP_AUTO_K8S_BMDP_NAME"], true);
        toggleField([".TP_AUTO_K8S_DP_NAME"], false);
        break;
      case "case.bmdp_config_dp_o11y":
        toggleField([".TP_AUTO_K8S_BMDP_NAME", ".TP_AUTO_DATA_PLANE_O11Y_SYSTEM_CONFIG"], true);
        toggleField([".TP_AUTO_K8S_DP_NAME"], false);
        break;
      case "case.bmdp_create_bw5dm":
        toggleField([".TP_AUTO_K8S_DP_NAME"], false);
        toggleField([
          ".TP_AUTO_K8S_BMDP_NAME",
          ".TP_BW5_CHART_REPO_USER_NAME",
          ".TP_BW5_JFROG_TOKEN",
          ".TP_ACTIVATION_ZIP_FILE",
          ".TP_BMDP_IMAGE_TAG_EMS",
          ".TP_BMDP_IMAGE_TAG_BW5EMSDM",
          ".TP_BMDP_IMAGE_TAG_BW5RVDM",
          ".TP_BMDP_IMAGE_TAG_BW6DM"
        ], true);
        break;
      case "case.bmdp_provision_capability":
        toggleField([".TP_AUTO_K8S_BMDP_NAME"], true);
        toggleField(['.TP_AUTO_K8S_DP_NAME'], false);
        break;
      case "case.bmdp_delete_bw5dm":
        toggleField([".TP_AUTO_K8S_BMDP_NAME", '.TP_AUTO_K8S_DP_NAME'], false);
        break;
    }
  });

  // Handle CLI automation case selection
  $("#cliAutoCase").on("change", function (e) {
    const selectedValue = e.target.value;
    // ActiveSpaces / Spring Boot are provision-only (REST, PCP-28817): the delete cases go
    // through tibcop, which does not know them, so they are not offered there.
    const provisionOnly = selectedValue !== "provision-capability";
    const capabilitySelect = document.getElementById("TIBCOP_CLI_CAPABILITY_ID");
    capabilitySelect.querySelectorAll("option.provision-only-capability").forEach((opt) => {
      opt.disabled = provisionOnly;
      opt.hidden = provisionOnly;
    });
    if (capabilitySelect.selectedOptions[0]?.disabled) {
      capabilitySelect.value = "";
    }
    // Hide all optional fields by default
    toggleField([
      '.TIBCOP_CLI_CAPABILITY_ID',
      '.TIBCOP_CLI_APP_ID',
      '.TIBCOP_CLI_APP_NAME',
      '.TIBCOP_CLI_STORAGE_RESOURCE_ID',
      '.TIBCOP_CLI_INGRESS_RESOURCE_ID',
      '.TIBCOP_CLI_MSG_DATA_RESOURCE_ID',
      '.TIBCOP_CLI_LOG_DATA_RESOURCE_ID',
      '.TIBCOP_CLI_EMS_NAME',
      '.TIBCOP_CLI_EMS_SIZING',
      '.TIBCOP_CLI_EMS_USE',
      '.TIBCOP_CLI_DEVHUB_NAME',
      '.TIBCOP_CLI_K8S_SECRET',
      '.TIBCOP_CLI_RESOURCE_NAME',
      '.TIBCOP_CLI_STORAGE_CLASS_NAME',
      '.TIBCOP_CLI_INGRESS_CLASS_NAME',
      '.TIBCOP_CLI_INGRESS_CONTROLLER',
      '.TIBCOP_CLI_FQDN',
      '.TIBCOP_CLI_RESOURCE_INSTANCE_ID',
      '.TIBCOP_CLI_EAR_FILE_PATH',
      '.TIBCOP_CLI_DEPLOY_CONFIG_FILE',
      '.TIBCOP_CLI_BWCE_VERSION',
      '.TIBCOP_CLI_FLOGO_VERSION',
      '.TIBCOP_CLI_BASE_IMAGE_TAG',
      '.TIBCOP_CLI_CAPABILITIES',
      '.build-and-deploy-note'
    ], false);

    // Reset the shared file upload field so a previous selection's file
    // (e.g. the activation license .zip) does not leak into other operations
    $('#TIBCOP_CLI_EAR_FILE_PATH').val('');
    const earUploadInput = document.getElementById('TIBCOP_CLI_EAR_FILE_UPLOAD');
    if (earUploadInput) earUploadInput.value = '';

    // Show fields for tplatform:list-apps operation
    if (selectedValue === "tplatform:list-apps") {

    }

    // Show CAPABILITY_ID and APP_ID fields for delete operation
    if (selectedValue === "delete-app") {
      toggleField(['.TIBCOP_CLI_CAPABILITY_ID', '.TIBCOP_CLI_APP_ID'], true);
    }

    // Spring Boot delete goes by app name (SB public API, PCP-28817); default the sample app.
    if (selectedValue === "springboot-delete-app") {
      toggleField(['.TIBCOP_CLI_APP_NAME'], true);
      const appNameInput = document.getElementById("TIBCOP_CLI_APP_NAME");
      if (!appNameInput.value.trim()) {
        appNameInput.value = ENV?.SPRINGBOOT_APP_NAME || "";
      }
    }

    // Show fields for tplatform:list-capabilities operation
    if (selectedValue === "tplatform:list-capabilities") {

    }

    // Show fields for provision-capability operation
    if (selectedValue === "provision-capability") {
      toggleField(['.TIBCOP_CLI_CAPABILITY_ID'], true);
      // Fields will be shown/hidden based on capability selection (handled by capability change event)
    }

    // Show fields for delete-capability-instance operation
    if (selectedValue === "delete-capability-instance") {
      toggleField(['.TIBCOP_CLI_CAPABILITY_ID'], true);
    }

    // Show fields for tplatform:list-resource-instances operation
    if (selectedValue === "tplatform:list-resource-instances") {

    }

    // Show fields for create-storage-resource operation
    if (selectedValue === "create-storage-resource") {
      toggleField(['.TIBCOP_CLI_RESOURCE_NAME', '.TIBCOP_CLI_STORAGE_CLASS_NAME'], true);
    }

    // Show fields for create-ingress-resource operation
    if (selectedValue === "create-ingress-resource") {
      toggleField([
        '.TIBCOP_CLI_RESOURCE_NAME',
        '.TIBCOP_CLI_FQDN',
        '.TIBCOP_CLI_INGRESS_CLASS_NAME',
        '.TIBCOP_CLI_INGRESS_CONTROLLER'
      ], true);
    }

    // Show fields for create-activation-file-resource operation
    // Uploads the activation license .zip; the server extracts the .bin to
    // upload/license-file.bin and uploads it via the CP license REST API.
    if (selectedValue === "create-activation-file-resource") {
      toggleField(['.TIBCOP_CLI_EAR_FILE_PATH'], true);
      updateFileUploadLabel(
        'Activation License File (.zip)',
        '.zip',
        'Upload the activation license .zip (the .bin is extracted automatically)',
        'Upload the activation license .zip'
      );
    }

    // Show fields for create-o11y-resources operation
    // No extra fields: it needs only CP URL, token and (optionally) DataPlane Name, all of
    // which are always visible. Leaving DataPlane Name empty creates the Global
    // observability resources alone; filling it also links that data plane to them.
    if (selectedValue === "create-o11y-resources") {

    }

    // Show fields for delete-resource-instance operation
    if (selectedValue === "delete-resource-instance") {
      toggleField(['.TIBCOP_CLI_RESOURCE_INSTANCE_ID'], true);
    }

    // Show fields for register-control-tower-dataplane operation (only in advanced mode)
    if (selectedValue === "tplatform:register-control-tower-dataplane") {
      const isAdvancedMode = document.getElementById('advancedModeToggle')?.checked || false;
      if (isAdvancedMode) {
        toggleField([
          '.TIBCOP_CLI_STORAGE_CLASS_NAME',
          '.TIBCOP_CLI_INGRESS_CLASS_NAME',
          '.TIBCOP_CLI_FQDN'
        ], true);
      }
    }

    // Show fields for bwce:list-versions operation
    if (selectedValue === "bwce:list-versions") {

    }

    // Show fields for bwce:provision-version operation
    if (selectedValue === "bwce:provision-version") {
      toggleField(['.TIBCOP_CLI_BWCE_VERSION'], true);
    }

    // Show fields for bwce:create-build operation
    // Note: BWCE version and base image tag are auto-fetched, so not shown
    if (selectedValue === "bwce:create-build") {
      toggleField([
        '.TIBCOP_CLI_EAR_FILE_PATH'
      ], true);
      updateFileUploadLabel('BWCE EAR File (.ear)');
    }

    // Show fields for bwce:deploy-app operation
    if (selectedValue === "bwce:deploy-app") {
      toggleField([
        '.TIBCOP_CLI_DEPLOY_CONFIG_FILE'
      ], true);
      loadPayloadConfig('bwce');
    }

    // Show fields for bwce-build-and-deploy operation (all fields)
    if (selectedValue === "bwce-build-and-deploy") {
      toggleField([
        '.TIBCOP_CLI_EAR_FILE_PATH',
        '.TIBCOP_CLI_DEPLOY_CONFIG_FILE',
          '.build-and-deploy-note'
      ], true);
      loadPayloadConfig('bwce');
      updateFileUploadLabel('BWCE EAR File (.ear)');
    }

    // Show fields for flogo:list-versions operation
    if (selectedValue === "flogo:list-versions") {

    }

    // Show fields for flogo:provision-version operation
    if (selectedValue === "flogo:provision-version") {
      toggleField(['.TIBCOP_CLI_FLOGO_VERSION'], true);
    }

    // Show fields for flogo:create-build operation
    if (selectedValue === "flogo:create-build") {
      toggleField([
        '.TIBCOP_CLI_EAR_FILE_PATH'
      ], true);
      updateFileUploadLabel('Flogo App File (.json, .flogo)');
    }

    // Show fields for flogo:deploy-app operation
    if (selectedValue === "flogo:deploy-app") {
      toggleField([
        '.TIBCOP_CLI_DEPLOY_CONFIG_FILE'
      ], true);
      loadPayloadConfig('flogo');
    }

    // Show fields for flogo-build-and-deploy operation (all fields)
    if (selectedValue === "flogo-build-and-deploy") {
      toggleField([
        '.TIBCOP_CLI_EAR_FILE_PATH',
        '.TIBCOP_CLI_DEPLOY_CONFIG_FILE',
          '.build-and-deploy-note'
      ], true);
      loadPayloadConfig('flogo');
      updateFileUploadLabel('Flogo App File (.json, .flogo)');
    }

    // Spring Boot (REST, PCP-28817) deploys the bundled sample app only, so it shows no file
    // field: a custom jar stays on GUI Automation.

    // ========== BW5CE Operations ==========
    // Show fields for bw5ce:list-versions operation
    if (selectedValue === "bw5ce:list-versions") {

    }

    // Show fields for bw5ce:provision-version operation
    if (selectedValue === "bw5ce:provision-version") {
      toggleField(['.TIBCOP_CLI_BWCE_VERSION'], true);
    }

    // Show fields for bw5ce:create-build operation
    if (selectedValue === "bw5ce:create-build") {
      toggleField([
        '.TIBCOP_CLI_EAR_FILE_PATH'
      ], true);
      updateFileUploadLabel('BW5CE EAR File');
    }

    // Show fields for bw5ce:deploy-app operation
    if (selectedValue === "bw5ce:deploy-app") {
      toggleField([
        '.TIBCOP_CLI_DEPLOY_CONFIG_FILE'
      ], true);
      loadPayloadConfig('bw5ce');
    }

    // Show fields for bw5ce-build-and-deploy operation (all fields)
    if (selectedValue === "bw5ce-build-and-deploy") {
      toggleField([
        '.TIBCOP_CLI_EAR_FILE_PATH',
        '.TIBCOP_CLI_DEPLOY_CONFIG_FILE',
          '.build-and-deploy-note'
      ], true);
      loadPayloadConfig('bw5ce');
      updateFileUploadLabel('BW5CE EAR File');
    }
  });

  // Handle capability selection for provision-capability
  $("#TIBCOP_CLI_CAPABILITY_ID").on("change", function (e) {
    const capability = e.target.value;
    const selectedCase = document.getElementById("cliAutoCase").value;

    // Only handle field visibility if we're in provision-capability mode
    if (selectedCase !== "provision-capability") {
      return;
    }

    // Hide all provision fields first
    toggleField([
      '.TIBCOP_CLI_STORAGE_RESOURCE_ID',
      '.TIBCOP_CLI_INGRESS_RESOURCE_ID',
      '.TIBCOP_CLI_MSG_DATA_RESOURCE_ID',
      '.TIBCOP_CLI_LOG_DATA_RESOURCE_ID',
      '.TIBCOP_CLI_EMS_NAME',
      '.TIBCOP_CLI_EMS_SIZING',
      '.TIBCOP_CLI_EMS_USE',
      '.TIBCOP_CLI_DEVHUB_NAME',
      '.TIBCOP_CLI_K8S_SECRET'
    ], false);

    if (capability === "TIBCOHUB") {
      // Show TIBCOHUB-specific fields
      toggleField([
        '.TIBCOP_CLI_STORAGE_RESOURCE_ID',
        '.TIBCOP_CLI_INGRESS_RESOURCE_ID',
        '.TIBCOP_CLI_DEVHUB_NAME',
        '.TIBCOP_CLI_K8S_SECRET'
      ], true);
    } else if (capability === "EMS") {
      // EMS-specific fields (PCP-24380). Note what is NOT here: Storage Resource ID and
      // Ingress Resource ID. EMS binds two DATA resources and takes no route at all, and
      // the CLI layer drops those two ids for EMS rather than forwarding them, so showing
      // them would offer a setting that does nothing.
      toggleField([
        '.TIBCOP_CLI_MSG_DATA_RESOURCE_ID',
        '.TIBCOP_CLI_LOG_DATA_RESOURCE_ID',
        '.TIBCOP_CLI_EMS_NAME',
        '.TIBCOP_CLI_EMS_SIZING',
        '.TIBCOP_CLI_EMS_USE'
      ], true);
    } else if (capability === "ACTIVESPACES") {
      // AS binds the Data Plane storage resource only (resolved or created when empty).
      toggleField(['.TIBCOP_CLI_STORAGE_RESOURCE_ID'], true);
    } else if (capability === "BWCE" || capability === "BW5CE" || capability === "FLOGO" || capability === "SPRINGBOOT") {
      // Show BWCE/BW5CE/FLOGO-specific fields
      // Note: Path prefix is now auto-calculated as /tibco/{capability}/{dataplane_id}
      toggleField([
        '.TIBCOP_CLI_STORAGE_RESOURCE_ID',
        '.TIBCOP_CLI_INGRESS_RESOURCE_ID'
      ], true);
    }
  });

  $('#DP_HOST_PREFIX').on('input', function () {
    const value = $(this).val();
    if (value) {
      $('#TP_AUTO_LOGIN_URL').val(replaceSubdomain(ENV.TP_AUTO_LOGIN_URL, value));
      $('#DP_USER_EMAIL').val(replaceEmailPrefix(ENV.DP_USER_EMAIL, value));
    }
  });

  $('#TIBCOP_CLI_CPURL').on('change', function () {
    const value = $(this).val();
    if (value) {
      // Remove everything after the domain in the URL
      const match = value.match(/^(https?:\/\/[^\/]+)/);
      if (match) {
        $(this).val(match[1]);
      }
    }
  });

  // Handle EAR file upload - show filename when selected
  $('#TIBCOP_CLI_EAR_FILE_UPLOAD').on('change', function () {
    const files = this.files;
    if (files && files.length > 0) {
      const filename = files[0].name;
      $('#TIBCOP_CLI_EAR_FILE_PATH').val(`${filename}`);
    } else {
      $('#TIBCOP_CLI_EAR_FILE_PATH').val('');
    }
  });

  $('#app_file').on('change', function () {
    const value = $(this).val();
    if (value) {
      const fileFullName = value.split('\\').pop().split('/').pop();
      if (!fileFullName) return;
      // filename will become app name, need to replace . and _ with -
      const fileName = fileFullName.split('.').slice(0, -1).join('.').replace(/[._]/g, "-");
      if (!fileName) return;
      const caseValue = document.getElementById("guiAutoCase").value;
      if (!caseValue) return;

      if (caseValue === "case.k8s_create_and_start_bwce_app") {
        $("#BWCE_APP_NAME").val(fileName);
      } else if (caseValue === "case.k8s_create_and_start_bw5ce_app") {
        $("#BW5CE_APP_NAME").val(fileName);
      } else if (caseValue === "case.k8s_create_and_start_flogo_app") {
        $("#FLOGO_APP_NAME").val(fileName);
      } else if (caseValue === "case.k8s_create_and_start_springboot_app") {
        $("#SPRINGBOOT_APP_NAME").val(fileName);
      }
    }
  });
}

// Clean the app_file input and reset the app name to default value from ENV
function cleanAppFileInput() {
  $('#app_file').val('');
  const caseValue = document.getElementById("guiAutoCase").value;
  if (!caseValue) return;

  if (caseValue === "case.k8s_create_and_start_bwce_app") {
    $("#BWCE_APP_NAME").val(ENV.BWCE_APP_NAME);
  } else if (caseValue === "case.k8s_create_and_start_bw5ce_app") {
    $("#BW5CE_APP_NAME").val(ENV.BW5CE_APP_NAME);
  } else if (caseValue === "case.k8s_create_and_start_flogo_app") {
    $("#FLOGO_APP_NAME").val(ENV.FLOGO_APP_NAME);
  } else if (caseValue === "case.k8s_create_and_start_springboot_app") {
    $("#SPRINGBOOT_APP_NAME").val(ENV.SPRINGBOOT_APP_NAME);
  }
}

function initInputValue(data) {
  Object.keys(data).forEach(key => {
    let element = document.getElementById(key);
    if (element) {
      const tagName = element.tagName.toUpperCase();
      // for input elements
      if (tagName === "INPUT") {
        switch (element.type) {
          case "checkbox":
            element.checked = data[key] === "true" || data[key] === true;
            break;
          default:
            element.value = data[key];
        }
      } else {
        element.textContent = data[key];
      }
    }
  });
}

function replaceSubdomain(url, newSubdomain) {
  return url.replace(/\/\/[^./]+/, `//${newSubdomain}`);
}
function replaceEmailPrefix(email, newPrefix) {
  return email.replace(/^[^@]+/, newPrefix);
}

function toggleField(fieldsSelector, isVisible) {
  fieldsSelector.forEach(selector => {
    $(selector).css("display", isVisible ? "flex" : "none");
  });
}
// Hide fields by default
function hideFields() {
  const fieldsSelector = [
    ".TP_AUTO_ADMIN_URL",
    ".CP_ADMIN_EMAIL",
    ".CP_ADMIN_PASSWORD",
    ".DP_HOST_PREFIX",
    ".TP_AUTO_MAIL_URL",
    ".TP_AUTO_TOKEN_NAME",
    ".TP_AUTO_K8S_BMDP_NAME",
    ".TP_AUTO_DATA_PLANE_O11Y_SYSTEM_CONFIG",
    ".TP_AUTO_K8S_DP_SERVICE_ACCOUNT_CREATION_ADDITIONAL_SETTINGS",
    ".BWCE_APP_NAME",
    ".BW5CE_APP_NAME",
    ".FLOGO_APP_NAME",
    ".SPRINGBOOT_APP_NAME",
    ".GITHUB_TOKEN",
    ".app_file",
    ".TP_BW5_CHART_REPO_USER_NAME",
    ".TP_BW5_JFROG_TOKEN",
    ".TP_ACTIVATION_ZIP_FILE",
    ".TP_BMDP_IMAGE_TAG_EMS",
    ".TP_BMDP_IMAGE_TAG_BW5EMSDM",
    ".TP_BMDP_IMAGE_TAG_BW5RVDM",
    ".TP_BMDP_IMAGE_TAG_BW6DM"
  ];
  // if TP_AUTO_TASK_FROM_LOCAL_SOURCE is not true, hide .TP_AUTO_KUBECONFIG, .IS_CLEAN_REPORT, .HEADLESS
  if (ENV?.["TP_AUTO_TASK_FROM_LOCAL_SOURCE"] !== "true") {
    fieldsSelector.push(".TP_AUTO_KUBECONFIG", ".IS_CLEAN_REPORT", ".HEADLESS");
  }
  toggleField(fieldsSelector, false);
}

function initTab() {
  const initialHash = window.location.hash;
  if (initialHash) {
    const tabId = initialHash.substring(1);
    if ($('#' + tabId).length) {
      activateTab(tabId);
    } else {
      activateTab('tab1');
    }
  } else {
    activateTab('tab1');
  }

  $('.tab-button').click(function () {
    const target = $(this).data('target');
    const tabId = target.substring(1);
    window.location.hash = tabId;
    activateTab(tabId);
  });

  $(window).on('hashchange', function () {
    const newHash = window.location.hash;
    const tabId = newHash.substring(1);
    // The Test Tools panel is only reachable while its tab button is shown.
    if (tabId === 'tab-tools' && $('#tab-tools-button').is(':hidden')) {
      return;
    }
    if ($('#' + tabId).length) {
      activateTab(tabId);
    }
  });
}

function activateTab(tabId) {
  $('.tab-button').removeClass('active');
  $('.tab-button[data-target="#' + tabId + '"]').addClass('active');

  $('.tab-content').removeClass('active');
  $('#' + tabId).addClass('active');
}

// Test Tools tab (PCP-25543). `subdomain` is a sibling of the Automation Hub's own
// `automation.` host under the same TP_DNS_DOMAIN (tp-base-on-prem recipe), so the URL is
// derived, never hardcoded. `key` matches the server's /get_test_tools response.
const TEST_TOOLS = [
  {
    key: 'mcp_hub_console', subdomain: 'test-console',
    name: 'Test Console', icon: 'fas fa-plug', iconClass: '',
    desc: 'Run and inspect the installed test packages (MCP Hub, tp-o11y-service) against this cluster.',
    release: 'helm release test-console · ns test-console',
  },
  {
    key: 'agent_orchestrator', subdomain: 'agent-orchestrator',
    name: 'Agent Orchestrator', icon: 'fas fa-diagram-project', iconClass: 'ao',
    desc: 'Drive agent workflows that call the MCP tools exposed by the gateway.',
    release: 'helm release agent-orchestrator · ns agent-orchestrator',
  },
];

async function loadTestTools() {
  try {
    const response = await fetch('/get_test_tools');
    if (!response.ok) {
      throw new Error(`/get_test_tools returned HTTP ${response.status}`);
    }
    return await response.json();
  } catch (error) {
    console.error("Error loading test tools:", error);
    return {};
  }
}

// "automation.<domain>" -> "<domain>"; otherwise (e.g. a local dev server) fall back to the
// CP DNS domain served by /get_env.
function testToolsDomain() {
  const host = window.location.hostname;
  if (host.startsWith('automation.')) {
    return host.substring('automation.'.length);
  }
  return ENV?.TP_AUTO_CP_DNS_DOMAIN || '';
}

function renderTestTools(installed) {
  const domain = testToolsDomain();
  const grid = document.getElementById('tools-grid');
  const tpl = document.getElementById('tool-card-template');
  grid.innerHTML = '';

  const shown = domain ? TEST_TOOLS.filter(t => installed?.[t.key] === true) : [];
  shown.forEach(t => {
    const url = `https://${t.subdomain}.${domain}/`;
    const card = tpl.content.cloneNode(true);
    card.querySelector('.tool-card').dataset.tool = t.key;
    card.querySelector('.tool-icon').classList.toggle('ao', t.iconClass === 'ao');
    card.querySelector('.tool-icon i').className = t.icon;
    card.querySelector('.tool-name').textContent = t.name;
    card.querySelector('.tool-desc').textContent = t.desc;
    card.querySelector('.tool-url').textContent = url;
    card.querySelector('.tool-meta').textContent = `Detected: ${t.release} · deployed`;
    card.querySelector('a.primary').href = url;
    const copyButton = card.querySelector('button.copy');
    copyButton.addEventListener('click', async () => {
      // navigator.clipboard only exists on a secure origin (https or localhost).
      let copied = false;
      try {
        await navigator.clipboard.writeText(url);
        copied = true;
      } catch (error) {
        console.error("Copy URL failed:", error);
      }
      copyButton.innerHTML = copied
        ? '<i class="fas fa-check"></i> Copied'
        : '<i class="fas fa-xmark"></i> Copy failed';
      setTimeout(() => { copyButton.innerHTML = '<i class="fas fa-copy"></i> Copy URL'; }, 1200);
    });
    grid.appendChild(card);
  });

  // Nothing installed -> no tab at all (not an empty tab). A #tab-tools deep link then
  // falls back to the first tab.
  $('#tab-tools-button').toggle(shown.length > 0);
  if (shown.length === 0 && $('#tab-tools').hasClass('active')) {
    activateTab('tab1');
  }
}

const cliSettingKeys = [
  "TIBCOP_CLI_CPURL",
  "TIBCOP_CLI_OAUTH_TOKEN"
];
const CLI_SETTING_KEY = "tibcoCliSettings";

function saveCliSetting(currentElement) {
  let settings = {};
  settings = Object.fromEntries(
    cliSettingKeys.map(key => {
      const element = document.getElementById(key);
      if (!element) return [key, ''];

      return [key, element.value || ''];
    })
  );

  localStorage.setItem(CLI_SETTING_KEY, JSON.stringify(settings));
}
function loadCliSetting() {
  const settings = localStorage.getItem(CLI_SETTING_KEY);
  if (settings) {
    const parsedSettings = JSON.parse(settings);
    initInputValue(parsedSettings);
  }
}

// GUI Automation secret pre-fill (PCP-22623). TPSEC-124 (f024) removed secrets from /get_env
// on purpose, so Admin/User Password can no longer be served by the backend. Mirror the CLI
// "Save to Local" pattern above to persist them per-browser via localStorage — no server-side
// secret exposure.
const guiSettingKeys = [
  "CP_ADMIN_PASSWORD",
  "DP_USER_PASSWORD"
];
const GUI_SETTING_KEY = "tibcoGuiSettings";

function saveGuiSetting() {
  // Merge into the existing stored object so saving from one password row while the other
  // field is hidden/empty for the selected case never clobbers a previously saved secret.
  let stored;
  try {
    stored = JSON.parse(localStorage.getItem(GUI_SETTING_KEY) || "{}");
  } catch (e) {
    stored = {};  // corrupted entry — start fresh instead of throwing on the save click
  }
  guiSettingKeys.forEach(key => {
    const element = document.getElementById(key);
    const value = element ? (element.value || "") : "";
    if (value) stored[key] = value;
  });
  localStorage.setItem(GUI_SETTING_KEY, JSON.stringify(stored));
}
function loadGuiSetting() {
  const settings = localStorage.getItem(GUI_SETTING_KEY);
  if (!settings) return;
  let parsedSettings;
  try {
    parsedSettings = JSON.parse(settings);
  } catch (e) {
    localStorage.removeItem(GUI_SETTING_KEY);  // corrupted entry — drop it so onload can't break
    return;
  }
  // Only apply the known secret keys, never arbitrary element ids from a tampered entry.
  const safe = {};
  guiSettingKeys.forEach(key => {
    if (parsedSettings[key] !== undefined) safe[key] = parsedSettings[key];
  });
  initInputValue(safe);
}

// Show/hide progress indicator
function toggleProgress(formElement, show) {
  const progressContainer = formElement.find('.progress-container')[0];
  if (progressContainer) {
    if (show) {
      progressContainer.classList.add('active');
    } else {
      progressContainer.classList.remove('active');
    }
  }
}

// Load default deploy config from bwce-payload.json on page load
async function loadDefaultDeployConfig() {
  // Load BWCE config by default
  await loadPayloadConfig('bwce');
}

// Only the most recent load may fill the textarea: a case change starts a load that nobody
// awaits, and an older response arriving last would overwrite a newer one (PCP-28817).
let payloadLoadSeq = 0;

async function loadPayloadConfig(type) {
  const seq = ++payloadLoadSeq;
  try {
    // Determine which payload file to load
    const payloadFile = type === 'flogo' ? 'flogo-payload.json' : (type === 'bw5ce' ? 'bw5ce-payload.json' : 'bwce-payload.json');
    const jsonPath = `/upload/${payloadFile}`;

    console.log(`Loading ${type.toUpperCase()} deploy config from: ${jsonPath}`);

    const response = await fetch(jsonPath);
    if (response.ok) {
      const jsonContent = await response.text();
      if (seq !== payloadLoadSeq) {
        return false;  // a newer load owns the textarea
      }
      // Pretty print JSON with 2-space indentation
      const jsonObject = JSON.parse(jsonContent);
      const formattedJson = JSON.stringify(jsonObject, null, 2);
      const textarea = document.getElementById("TIBCOP_CLI_DEPLOY_CONFIG_FILE");
      if (textarea) {
        textarea.value = formattedJson;
        console.log(`${type.toUpperCase()} deploy config loaded successfully`);

        // Add simple syntax highlighting on input (only once)
        textarea.removeEventListener('input', handleJSONInput);
        textarea.addEventListener('input', handleJSONInput);
        return true;  // callers that must not run on a stale payload check this (PCP-28817)
      }
      console.warn('TIBCOP_CLI_DEPLOY_CONFIG_FILE textarea not found');
    } else {
      console.warn(`Could not load ${payloadFile}, status: ${response.status}`);
    }
  } catch (error) {
    console.error(`Error loading ${type} deploy config:`, error);
  }
  return false;
}

function handleJSONInput() {
  highlightJSON(this);
}

// Simple JSON syntax highlighting
function highlightJSON(textarea) {
  try {
    // Validate JSON
    const jsonObject = JSON.parse(textarea.value);
    // If valid, remove any error styling
    textarea.classList.remove('invalid');
  } catch (e) {
    // If invalid, add error styling
    textarea.classList.add('invalid');
  }
}

// Update file upload label based on operation type
function updateFileUploadLabel(labelText, acceptTypes = '.ear,.json,.flogo', hintText = null, placeholderText = 'Leave empty to use default') {
  const labelElement = document.getElementById('TIBCOP_CLI_FILE_UPLOAD_LABEL');
  if (labelElement) {
    labelElement.textContent = labelText;
  }
  const fileInput = document.getElementById('TIBCOP_CLI_EAR_FILE_UPLOAD');
  if (fileInput) {
    fileInput.accept = acceptTypes;
  }
  // Override the help hint when provided, otherwise restore the app-file default
  const hintElement = document.getElementById('TIBCOP_CLI_EAR_FILE_DEFAULT_HINT');
  if (hintElement) {
    hintElement.textContent = hintText !== null ? hintText : (hintElement.dataset.defaultHint || hintElement.textContent);
  }
  const pathInput = document.getElementById('TIBCOP_CLI_EAR_FILE_PATH');
  if (pathInput) {
    pathInput.placeholder = placeholderText;
  }
}

// Initialize Advanced Mode Toggle
// Uses DOM removal/insertion instead of CSS display:none because
// browsers do not reliably support hiding <optgroup>/<option> via CSS.
function initAdvancedModeToggle() {
  const advancedModeToggle = document.getElementById('advancedModeToggle');
  if (!advancedModeToggle) return;

  const cliSelect = document.getElementById('cliAutoCase');
  if (!cliSelect) return;

  // Snapshot elements and create comment markers so we know where to re-insert.
  const advancedGroups = [];  // { element, marker }
  const simpleModeOpts = [];  // { element, marker }

  cliSelect.querySelectorAll('.advanced-optgroup').forEach(el => {
    const marker = document.createComment('advanced-optgroup:' + el.label);
    el.parentNode.insertBefore(marker, el);
    advancedGroups.push({ element: el, marker });
  });

  cliSelect.querySelectorAll('.simple-mode-option').forEach(el => {
    const marker = document.createComment('simple-mode-option:' + el.value);
    el.parentNode.insertBefore(marker, el);
    simpleModeOpts.push({ element: el, marker });
  });

  let isInitialLoad = true;

  advancedModeToggle.addEventListener('change', function () {
    const isAdvancedMode = this.checked;

    // Visual feedback (skip on initial load)
    if (!isInitialLoad) {
      cliSelect.classList.add('mode-switching');
      setTimeout(() => cliSelect.classList.remove('mode-switching'), 600);
    }
    cliSelect.classList.toggle('advanced-mode-active', isAdvancedMode);
    isInitialLoad = false;

    // Toggle advanced optgroups via DOM removal/insertion
    advancedGroups.forEach(({ element, marker }) => {
      if (isAdvancedMode) {
        // Re-insert after its marker
        marker.parentNode.insertBefore(element, marker.nextSibling);
      } else {
        // Remove from DOM; reset selection if needed
        if (element.parentNode) {
          element.querySelectorAll('option').forEach(opt => {
            if (cliSelect.value === opt.value) {
              cliSelect.value = '--Select Case--';
            }
          });
          element.remove();
        }
      }
    });

    // Toggle simple-mode options (visible in simple mode, hidden in advanced)
    simpleModeOpts.forEach(({ element, marker }) => {
      if (isAdvancedMode) {
        if (element.parentNode) {
          if (cliSelect.value === element.value) {
            cliSelect.value = '--Select Case--';
          }
          element.remove();
        }
      } else {
        marker.parentNode.insertBefore(element, marker.nextSibling);
      }
    });

    // Re-trigger case selection change to update field visibility
    $(cliSelect).trigger('change');
  });

  // Set initial state: advanced mode OFF
  advancedModeToggle.checked = false;
  advancedModeToggle.dispatchEvent(new Event('change'));
}
