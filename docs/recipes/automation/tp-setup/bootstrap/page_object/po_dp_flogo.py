#
# Copyright 2025 Cloud Software Group, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

from utils.color_logger import ColorLogger
from utils.naming import app_build_name_pattern
from utils.util import Util
from utils.helper import Helper
from utils.env import ENV
from utils.report import ReportYaml
from page_object.po_dataplane import PageObjectDataPlane
from page_object.po_dp_config import PageObjectDataPlaneConfiguration

class PageObjectDataPlaneFlogo(PageObjectDataPlane):
    po_dp_config = None
    capability = "flogo"
    def __init__(self, page):
        self.po_dp_config = PageObjectDataPlaneConfiguration(page)
        super().__init__(page)

    def selector_header_dp_name(self):
        selector = super().selector_header_dp_name()
        if not self.is_fresco:
            selector = "flogo-capability-header .dp-sec-name"
        return selector

    def selector_header_app_name(self):
        selector = super().selector_header_app_name()
        if not self.is_fresco:
            selector = ".app-name-section .name"
        return selector

    def selector_header_app_scale_input(self):
        selector = super().selector_header_app_scale_input()
        if not self.is_fresco:
            selector = "flogo-app-run-status input.scale-field"
        return selector

    def selector_header_app_action_btn(self):
        selector = super().selector_header_app_action_btn()
        if not self.is_fresco:
            selector = "flogo-app-run-status button:not([disabled])"
        return selector

    def selector_dialog_header(self):
        selector = ".modal-header"
        if self.is_fresco:
            selector = ".pl-modal__header"
        return selector

    def flogo_provision_capability(self, dp_name):
        capability = self.capability
        if ReportYaml.is_capability_for_dataplane_created(dp_name, capability):
            ColorLogger.success(f"In {ENV.TP_AUTO_REPORT_YAML_FILE} file, capability '{capability}' is already created in DataPlane '{dp_name}'.")
            return
        ColorLogger.info("Flogo Provisioning capability...")
        self.goto_dataplane(dp_name)
        if self.page.locator("capability-card #flogo").is_visible():
            ColorLogger.success("Flogo capability is already provisioned.")
            ReportYaml.set_capability(dp_name, capability)
            return

        print("Checking if 'Provision a capability' button is visible.")
        if Util.check_dom_visibility(self.page, self.page.locator('button', has_text="Provision a capability"), 10, 100):
            print("'Provision a capability' button is visible.")
            ColorLogger.success(f"Data Plane '{dp_name}' status is running.")
            self.page.locator('button', has_text="Provision a capability").click()
            print("Clicked 'Provision a capability' button")
            self.page.wait_for_timeout(2000)
            print(f"Waiting for capability list is loaded")
            self.page.locator(".capability-select-container").wait_for(state="visible")
            Util.click_button_until_enabled(self.page, self.page.locator('#FLOGO-capability-select-button'))
            print("Clicked 'Provision TIBCO Flogo® Enterprise' -> 'Start' button")

            print("Waiting for Flogo capability page is loaded")
            self.page.locator(".resources-content").wait_for(state="visible")
            print("Flogo capability page is loaded")
            self.page.wait_for_timeout(3000)

            if self.page.locator('#storage-class-resource-table').is_visible():
                storage_row_locator = self.page.locator('#storage-class-resource-table tr', has=self.page.locator('td', has_text=ENV.TP_AUTO_STORAGE_CLASS))
                print(f"Checking Storage Class table has '{ENV.TP_AUTO_STORAGE_CLASS}' visible...")
                if not Util.check_dom_visibility(self.page, storage_row_locator, 2, 4):
                    ColorLogger.info(f"Adding Storage Class: {ENV.TP_AUTO_STORAGE_CLASS} for {self.capability} capability")
                    if self.page.locator("#add-storage-resource-storage-class-btn").is_visible():
                        self.page.locator("#add-storage-resource-storage-class-btn").click()
                        print("Clicked 'Adding Storage Class' button")
                        # Adding Storage Class dialog popup
                        self.po_dp_config.add_storage(ENV.TP_AUTO_STORAGE_CLASS)

                if Util.check_dom_visibility(self.page, storage_row_locator, 3, 6):
                    self.select_resource_row(storage_row_locator.first)
                    print(f"Selected '{ENV.TP_AUTO_STORAGE_CLASS}' Storage Class for {self.capability} capability")
                else:
                    Util.exit_error(f"'{ENV.TP_AUTO_STORAGE_CLASS}' Storage Class is still not available, please check if it is provisioned in Data Plane '{dp_name}'", self.page, f"{self.capability}_provision_capability.png")

            if ENV.TP_AUTO_INGRESS_OBJECT == "gateway":
                # CP 1.17 wizard splits Ingress vs Gateway via an `ingressRouteType-GATEWAYAPI`
                # radio. CP 1.18 dropped that radio: Ingress and Gateway entries coexist in a
                # single Route Resource table and the row is selected directly. Click the
                # radio only when present.
                gw_radio = self.page.locator('label[for="ingressRouteType-GATEWAYAPI"]')
                if gw_radio.is_visible():
                    gw_radio.click()
                    self.page.wait_for_timeout(2000)
                    print("Selected 'Gateway API' radio button (CP 1.17 wizard)")
                else:
                    print("'Gateway API' radio not present (CP 1.18 wizard) — picking row directly")
                route_resource_name = ENV.TP_AUTO_GATEWAY_CONTROLLER_FLOGO
            else:
                route_resource_name = ENV.TP_AUTO_INGRESS_CONTROLLER_FLOGO

            # CP 1.18+ renamed #ingress-resource-table to #route-resource-table
            ingress_table_sel = "#ingress-resource-table, #route-resource-table"
            if self.page.locator(ingress_table_sel).first.is_visible():
                print(f"Checking Ingress/Route table has '{route_resource_name}' visible...")
                if not Util.check_dom_visibility(self.page, self.page.locator(ingress_table_sel).first.locator('tr', has=self.page.locator('td', has_text=route_resource_name)), 2, 4):
                    if ENV.TP_AUTO_INGRESS_OBJECT != "gateway":
                        ColorLogger.info(f"Adding Ingress/Route: {route_resource_name} for Flogo capability")
                        add_btn_sel = "#add-ingress-resource-ingress-controller-btn, #add-route-resource-btn"
                        if self.page.locator(add_btn_sel).first.is_visible():
                            self.page.locator(add_btn_sel).first.click()
                            print("Clicked 'Add Ingress/Route Resource' button")
                            self.po_dp_config.add_ingress_controller(
                                ENV.TP_AUTO_INGRESS_CONTROLLER, route_resource_name,
                                ENV.TP_AUTO_INGRESS_CONTROLLER_CLASS_NAME, ENV.TP_AUTO_FQDN_FLOGO,
                                "route" if self.page.locator('#route-resource-table').is_visible() else "ingress"
                            )

                if Util.check_dom_visibility(self.page, self.page.locator(ingress_table_sel).first.locator('tr', has=self.page.locator('td', has_text=route_resource_name)), 3, 6):
                    self.select_resource_row(self.page.locator(ingress_table_sel).first.locator('tr', has=self.page.locator('td', has_text=route_resource_name)))
                    print(f"Selected '{route_resource_name}' Ingress/Route for Flogo capability")
                else:
                    Util.exit_error(f"'{route_resource_name}' Ingress/Route is still not available, please check if it is provisioned in Data Plane '{dp_name}'", self.page, f"{self.capability}_provision_capability.png")

            self.page.locator("#btnNextCapabilityProvision").click()
            print("Clicked Flogo 'Next' button, finished step 1")
            # CP 1.18+ removed the EULA checkbox; step 2 shows license info
            # with #qaNextToRecipe directly enabled. Try both indicators.
            step2_sel = ".eula-container input, #qaNextToRecipe"
            is_step2_loaded = Util.refresh_until_success(self.page,
                                                         self.page.locator(step2_sel).first,
                                                         self.page.locator(step2_sel).first,
                                                         "Flogo Capability step 2 is loaded.")
            if is_step2_loaded:
                if self.page.locator(".eula-container input").is_visible():
                    self.page.locator(".eula-container input").click()
                    print("Clicked Flogo 'EUA' checkbox")
                    self.page.wait_for_timeout(500)
                else:
                    print("No EULA checkbox (CP 1.18+), skipping")

                # for 'Preview / Customize Recipe' step
                if Util.check_dom_visibility(self.page, self.page.locator("#qaNextToRecipe"), 2, 2):
                    self.page.locator("#qaNextToRecipe").click()
                    print(f"Clicked Flogo 'Next' button, finished step 2, 'Preview / Customize Recipe' step page is loaded")

                # Wait for step 3 provision button to appear (confirms page loaded)
                self.page.locator("#qaProvisionFlogo").wait_for(state="visible", timeout=10000)

                # CP 1.18+ moved EUA checkbox from step 2 to step 3
                if self.page.locator(".eula-container input").is_visible() and not self.page.locator(".eula-container input").is_checked():
                    self.page.locator(".eula-container input").click()
                    print("Clicked Flogo 'EUA' checkbox on step 3")
                    self.page.wait_for_timeout(500)

                self.page.locator("#qaProvisionFlogo:not([disabled])").wait_for(state="visible", timeout=30000)
                self.page.locator("#qaProvisionFlogo").click()
                print("Clicked 'Flogo Provision Capability' button, waiting for Flogo Capability Provision Request Completed")
                if Util.check_dom_visibility(self.page, self.page.locator(".notification-message", has_text="Successfully provisioned Flogo"), 5, 30):
                    ColorLogger.success("Provision Flogo capability successful.")
                else:
                    ColorLogger.warning("Provision Flogo capability successful message is not displayed, the Provision flogo may not succeed.")
                self.page.locator("#qaBackToDP").click()
                print("Clicked 'Go Back To Data Plane Details' button")
            else:
                Util.exit_error("Flogo Capability step 2 is not loaded.", self.page, "flogo_provision_capability.png")
        else:
            Util.exit_error("'Provision a capability' button is not visible.", self.page, "flogo_provision_capability.png")

        print("Reload Data Plane page, and check if Flogo capability is provisioned...")
        Util.refresh_page(self.page)
        print("Waiting for Flogo capability is in capability list...")
        is_dataplane_container_available = Util.check_dom_visibility(self.page, self.page.locator(".data-plane-container"), 5, 20, True)
        if is_dataplane_container_available and self.is_capability_provisioned(capability):
            ColorLogger.success("Flogo capability is in capability list")
            ReportYaml.set_capability(dp_name, capability)
        else:
            Util.warning_screenshot("Flogo capability is not in capability list", self.page, "flogo_provision_capability-2.png")

    def flogo_provision_connector(self, dp_name, app_name):
        capability = self.capability
        if ReportYaml.get_capability_info(dp_name, capability, "provisionConnector") == "true":
            ColorLogger.success(f"In {ENV.TP_AUTO_REPORT_YAML_FILE} file, '{capability}' Connector is already created in DataPlane '{dp_name}'.")
            return
        ColorLogger.info("Flogo Provisioning connector...")
    
        # if app is created, not need to check capability status
        is_check_status = True
        if ReportYaml.is_app_created(dp_name, capability, app_name) or self.is_app_created(capability, app_name):
            is_check_status = False
            print(f"'{capability}'App '{app_name}' has been created, no need to check '{capability}' capability status")

        capability_selector_path = ".capability-connectors-container .total-capability"
        self.goto_capability(dp_name, capability, capability_selector_path, is_check_status)
    
        self.page.locator(capability_selector_path).wait_for(state="visible")
        print("Flogo capability page loaded, Checking connectors...")
        self.page.wait_for_timeout(3000)
    
        connectors = [text.strip() for text in self.page.locator(".capability-connectors-container td:first-child").all_inner_texts()]
        # Note: check 2 times, because sometimes Flogo connectors cannot be loaded in time
        # if connectors is empty, reload page, and check again, only check 2 times, if still empty, exit for loop
        for i in range(2):
            if connectors:
                break
            Util.refresh_page(self.page)
            self.page.locator(capability_selector_path).wait_for(state="visible")
            print("Flogo capability page loaded, Checking connectors...")
            self.page.wait_for_timeout(3000)
            connectors = [text.strip() for text in self.page.locator(".capability-connectors-container td:first-child").all_inner_texts()]
    
        print(f"Flogo Connectors: {connectors}")
        required_connectors = {"Flogo", "General"}
        if required_connectors.issubset(set(connectors)):
            ColorLogger.success("Flogo connectors are already provisioned.")
            ReportYaml.set_capability_info(dp_name, capability, "provisionConnector", True)
            self.page.locator(self.selector_header_dp_name(), has_text=dp_name).click()
            print(f"Clicked menu navigator Data Plane '{dp_name}', go back to Data Plane detail page")
            return
    
        print("Start Create Flogo app connector...")
    
        self.page.locator(".capability-buttons", has_text="Provision Flogo & Connectors").wait_for(state="visible")
        self.page.locator(".capability-buttons", has_text="Provision Flogo & Connectors").click()
        print("Clicked 'Provision Flogo & Connectors' button")
        # self.page.locator(".versions-container label", has_text="HTTP").wait_for(state="visible")
        # self.page.locator(".versions-container label", has_text="HTTP").click()
        # self.page.locator(".versions-container label", has_text="Websocket").scroll_into_view_if_needed()
        # self.page.locator(".versions-container label", has_text="Websocket").click()
        # print("Selected 'HTTP' and 'Websocket' connectors")
        self.page.locator("#qaPluginProvision").click()
        print("Clicked 'Provision' button")
        self.page.locator("flogo-plugins-provision-finish .complete").wait_for(state="visible")
        self.page.locator(".finish-buttons-container button", has_text="View Integration Capabilities details").click()
        print("Clicked 'View Integration Capabilities detail' button")
        if required_connectors.issubset(set(connectors)):
            ColorLogger.success("Provision Flogo & Connectors successful.")
            ReportYaml.set_capability_info(dp_name, capability, "provisionConnector", True)
        self.page.locator(self.selector_header_dp_name(), has_text=dp_name).click()
        print(f"Clicked menu navigator Data Plane '{dp_name}', go back to Data Plane detail page")
    
    # app_build_name_pattern() used to be defined here. It moved to utils/naming.py in
    # PCP-24380: the EMS capability card needs exactly the same anchored matcher (a Data
    # Plane can hold both `ems-sn` and `ems-sn-2`), and po_dp_ems importing po_dp_flogo to
    # get it would be a sideways dependency between two unrelated capability wizards. The
    # regex, and the two live investigations behind its boundary, are documented there.

    def app_build_rows(self, app_name):
        """App build table rows whose NAME cell is app_name - deliberately NOT narrowed.

        Every caller that touches the app build table goes through this, because the
        table can legitimately hold more than one row for the same app name and an
        un-narrowed locator is a Playwright strict-mode violation waiting to happen:

            locator(".app-build-container td:first-child").filter(has_text="rest-flogo-1")
            resolved to 2 elements

        That is PCP-24348. A run created a duplicate build, and from then on the very
        check that should have answered "a build already exists, skip creating one"
        RAISED instead of answering - so the step could never self-heal and every
        retry failed at the same selector. Narrow with `.first` to ask whether a build
        exists; the row count is only interesting to a caller that wants the count.

        The name is matched on the FIRST cell, so a build id or a date column cannot
        satisfy it, and it is matched with an anchored pattern rather than a bare
        substring - see app_build_name_pattern().

        On a TRUE duplicate, callers take `.first`, i.e. DOM order. PCP-24348's review
        asked for that pick to be made on the row's STATUS instead - prefer a build in a
        successful/terminal state - and PCP-24359 went to a live CP (1.21) to build that
        selector. There is none to build: the App Builds table is
        `Name | ID | Created By | Created | Tags | Included Connectors | actions`, no
        column carries a state, no header is sortable, the row action menu is
        `Check Usage / Deploy / Export Flogo File / Export App Build`, and the payload the
        table renders - `{buildId, name, createdBy, createdDate, connectorsUsed,
        flogoBaseVersion, nonDPBuild}` - has no status field either. A Flogo app build is
        not a stateful object once listed; it is listed because it was created.

        So "prefer the successful one" cannot be expressed, and on a true duplicate there
        is nothing to prefer: both rows are the same app name built from the same uploaded
        file. What actually put a WRONG build under `.first` was the name matcher, not the
        ordering - a `rest-flogo-1.2` row matching `rest-flogo-1` and sorting above it -
        and that is fixed at the source in app_build_name_pattern(). Ordering is left
        alone deliberately rather than replaced with a guess: the only remaining
        discriminator is the `Created` cell, and parsing a locale-formatted date (it
        renders with a U+202F narrow no-break space) to pick between two equivalent builds
        would add a locale-dependent failure mode to buy nothing.
        """
        return self.page.locator(".app-build-container tr").filter(
            has=self.page.locator("td:first-child",
                                  has_text=app_build_name_pattern(app_name)))

    def flogo_app_build_and_deploy(self, dp_name, app_file_name, app_name):
        capability = self.capability
        if ReportYaml.get_capability_info(dp_name, capability, "appBuild") == "true":
            ColorLogger.success(f"In {ENV.TP_AUTO_REPORT_YAML_FILE} file, '{capability}' App Build '{app_name}' is already created in DataPlane '{dp_name}'.")
            return
        ColorLogger.info("Flogo Creating app build...")
    
        # if app is created, not need to check capability status
        is_check_status = True
        if ReportYaml.is_app_created(dp_name, capability, app_name) or self.is_app_created(capability, app_name):
            is_check_status = False
            print(f"'{capability}'App '{app_name}' has been created, no need to check '{capability}' capability status")
        self.goto_capability(dp_name, capability, ".capability-connectors-container .total-capability", is_check_status)
    
        print("Flogo Checking app build...")
        # `.first`: this guard is what makes the step idempotent, so it has to survive the
        # very state a failed attempt leaves behind - one or MORE builds named app_name.
        # See app_build_rows().
        is_app_build_created = Util.refresh_until_success(self.page,
                                                          self.app_build_rows(app_name).first,
                                                          self.page.locator(".app-build-container"),
                                                          "Flogo capability page loaded, Checking Flogo App Builds...")

        if is_app_build_created:
            build_count = self.app_build_rows(app_name).count()
            ColorLogger.success(f"Flogo app build {app_name} is already created.")
            if build_count > 1:
                # Not fatal - the deploy below acts on the FIRST matching row, which is
                # enough to get past the step - but which of the duplicates that is, is
                # not something this code decides. Duplicates only ever come from a retry
                # that created a second build, so say so loudly rather than leaving it to
                # be discovered in the CP UI.
                Util.warning_screenshot(f"Data Plane '{dp_name}' has {build_count} Flogo app builds named '{app_name}'; "
                                        f"the extra one(s) should be deleted.", self.page, "flogo_app_build_duplicate.png")
            ReportYaml.set_capability(dp_name, capability)
            ReportYaml.set_capability_info(dp_name, capability, "appBuild", True)
            return

        print("Start Create Flogo app build...")

        if not self.page.locator(".capability-buttons", has_text="Create New App Build And Deploy").is_visible():
            Util.exit_error(f"{self.capability} 'Create New App Build And Deploy' button is not visible, check {self.capability} provision page.", self.page, f"{self.capability}_app_build_and_deploy.png")
    
        self.page.locator(".capability-buttons", has_text="Create New App Build And Deploy").click()
        print("Clicked 'Create New App Build And Deploy' button")
    
        # step1: Upload Files
        self.page.locator("ul.items .is-active .step-text", has_text="Upload Files").wait_for(state="visible")
        print("Flogo 'App Build & Deploy' Step 1: 'Upload Files' page is loaded")
        file_path = Helper.get_app_file_fullpath(app_file_name)
        # PCP-25435: set_input_files() needs no visibility — no page.evaluate() (CSP-unsafe) needed.
        self.page.locator('input[type="file"]').set_input_files(file_path)
        print(f"Selected file: {file_path}")
        self.page.locator('app-upload-file .dropzone-file-name', has_text=app_file_name).wait_for(state="visible")
        self.page.locator('#qaUploadApp').click()
        print("Clicked 'Upload Selected File' button")
        self.page.locator('.upload-main-title', has_text="File Uploaded Successfully").wait_for(state="visible")
        print(f"File '{app_file_name}' Uploaded Successfully")
        self.page.locator('#qaNextAppDeploy').click()
        print("Clicked 'Next' button")
    
        # step2: Select Versions
        self.page.locator("#build-name").wait_for(state="visible")
        self.page.wait_for_timeout(2000)
        active_title = self.page.locator("ul.items .is-active .step-text").inner_text()
        print(f"Flogo 'App Build & Deploy' Step 2: '{active_title}' page is loaded")
        if self.page.locator(".flogo-version-form-container .version-field-container .provision-link").is_visible():
            with self.page.context.expect_page() as new_page_info:
                self.page.locator(".flogo-version-form-container .version-field-container .provision-link").click()
                print("Clicked 'Provision Flogo in another tab' link")
    
            new_page = new_page_info.value
            ColorLogger.success("New window detected and captured.")
            new_page.locator(".versions-container label", has_text="HTTP").click()
            new_page.locator(".versions-container label", has_text="Websocket").scroll_into_view_if_needed()
            new_page.locator(".versions-container label", has_text="Websocket").click()
            print("Selected 'HTTP' and 'Websocket' connectors")
            new_page.locator("#qaPluginProvision").click()
            new_page.close()
            ColorLogger.success("Provision Flogo & Connectors successful.")
            print("Wait for 5 seconds, then clicked 'Refresh List' button")
            self.page.wait_for_timeout(5000)
            self.page.locator(".refresh-link", has_text="Refresh List").click()
            self.page.wait_for_timeout(1000)
            # check if Flogo version and Connectors General version is loaded
            for _ in range(3):
                flogo_version_value = self.page.locator(".flogo-version-container flogo-tp-dropdown input").input_value().strip()
                flogo_general_value = self.page.locator(".provisioned-container flogo-tp-dropdown input").nth(0).input_value().strip()
                if flogo_version_value and flogo_general_value:
                    print(f"Flogo version {flogo_version_value} is loaded")
                    print(f"Connectors General version {flogo_general_value} is loaded")
                    break
                print("Flogo or Connectors General version is not loaded, will click 'Refresh List' button")
                self.page.locator(".refresh-link", has_text="Refresh List").click()
                print("Clicked 'Refresh List' button, then wait for 5 seconds")
                self.page.wait_for_timeout(5000)
    
        # namespace picker is for 1.4 and 1.3
        if self.page.locator("flogo-namespace-picker input").is_visible():
            self.flogo_app_build_and_deploy_select_namespace()
    
        # click 'Next' button in step2
        self.page.locator('#qaNextAppDeploy').click()
        print("Clicked 'Next' button")
    
        # step3:
        self.page.wait_for_timeout(2000)
        active_title = self.page.locator("ul.items .is-active .step-text").inner_text()
        print(f"Flogo 'App Build & Deploy' Step 3: '{active_title}' page is loaded")
        # if step3 is "Finished", will deploy app later, it is for 1.5 version
        # click "Deploy App" button will go to "Resource Configurations" step,
        # same as 1.4 version, and then deploy flogo app from "Resource Configurations" step
        if active_title == "Finished":
            if Util.wait_for_success_message(self.page, 5) is False:
                Util.exit_error(f"API return failed message, failed to create Flogo {app_name} app build", self.page, "flogo_app_build_and_deploy.png")

            # There used to be a hard wait_for() on the in-progress line 'Creating new app
            # build...' here. That line is TRANSIENT: a build that reaches the terminal
            # state before the check runs never shows it, and the step died on a bare 30s
            # Playwright timeout - with the build already created. The retry then created a
            # SECOND build with the same name (PCP-24348). Only the terminal state is worth
            # gating on, so wait for that one and let the poll do the reporting (rule #5).
            print("Waiting for 'Successfully created app build'")
            if Util.check_dom_visibility(self.page, self.page.locator('.finish-container .step-description', has_text="Successfully created app build"),3, 300):
                print(f"Successfully created Flogo {app_name} app build")
                self.page.locator('.finish-buttons-container button', has_text="Deploy App").wait_for(state="visible")
                self.page.locator('.finish-buttons-container button', has_text="Deploy App").click()
                print("Clicked 'Deploy App' button from Finish tab")
                self.page.locator('.app-managed-container .deploy-app button', has_text="Deploy App").nth(0).wait_for(state="visible")
                self.page.locator('.app-managed-container .deploy-app button', has_text="Deploy App").nth(0).click()
                print("Clicked 'Deploy App' button from Deploy App Dialog")
            else:
                Util.exit_error(f"No success message is seen, Failed to create Flogo {app_name} app build", self.page, "flogo_app_build_and_deploy.png")
    
            self.page.fill("#app-name", app_name)
            print(f"Filled Application Name: {app_name}")
            self.flogo_app_build_and_deploy_select_namespace()
    
        # below steps is after "Resource Configurations" step
        self.page.locator('#qaResourceAppDeploy').click()
        print("Clicked 'Deploy App' button")
    
        self.page.locator('.finish-container .deploy-banner-icon').wait_for(state="visible")
        ColorLogger.success(f"Created Flogo app build '{app_name}' Successfully")
        print("Check if Flogo app deployed successfully...")
        if Util.check_dom_visibility(self.page, self.page.locator('flogo-tp-pl-icon[icon="pl-icon-critical-error"]'),3, 9):
            Util.exit_error(f"Flogo app build '{app_name}' is not deployed.", self.page, "flogo_app_build_and_deploy_deploy.png")
    
        print("No deploy error, continue waiting for deploy status...")
        if Util.check_dom_visibility(self.page, self.page.locator('.finish-container .step-description', has_text="Successfully deployed App"), 15, 300):
            ColorLogger.success(f"Flogo app build '{app_name}' is deployed.")
            ReportYaml.set_capability_info(dp_name, capability, "appBuild", True)
    
    def flogo_app_build_and_deploy_select_namespace(self):
        self.page.locator("flogo-namespace-picker input").click()
        print(f"Clicked 'Namespace' dropdown, and waiting for namespace: {ENV.TP_AUTO_K8S_DP_NAMESPACE}")
        self.page.wait_for_timeout(1000)
        if not self.page.locator("flogo-namespace-picker .namespace-dropdown li", has_text=ENV.TP_AUTO_K8S_DP_NAMESPACE).is_visible():
            Util.exit_error(f"Namespace '{ENV.TP_AUTO_K8S_DP_NAMESPACE}' is not list in the dropdown.", self.page, "flogo_app_build_and_deploy.png")
    
        self.page.locator("flogo-namespace-picker .namespace-dropdown li", has_text=ENV.TP_AUTO_K8S_DP_NAMESPACE).click()
        print(f"Selected namespace: {ENV.TP_AUTO_K8S_DP_NAMESPACE}")
        self.page.locator(".eula-container").click()
        print("Clicked 'EUA' checkbox")
    
    def flogo_app_deploy(self, dp_name, app_name):
        capability = self.capability
        if ReportYaml.is_app_created(dp_name, capability, app_name):
            ColorLogger.success(f"In {ENV.TP_AUTO_REPORT_YAML_FILE} file, '{capability}' App '{app_name}' is already created in DataPlane '{dp_name}'.")
            return
        ColorLogger.info(f"Flogo Deploying app '{app_name}'...")
        dp_name_space = ENV.TP_AUTO_K8S_DP_NAMESPACE

        self.goto_dataplane(dp_name)
        print(f"Checking if {self.capability} app '{app_name}' is in dataplane {dp_name}.")
        if self.page.locator(self.selector_app_name_link(), has_text=self.app_name_text(app_name)).first.is_visible():
            ColorLogger.success(f"Flogo app '{app_name}' in dataplane {dp_name} is already deployed.")
            ReportYaml.set_capability_app(dp_name, capability, app_name)
            return
    
        # if app is created, not need to check capability status
        is_check_status = True
        if ReportYaml.is_app_created(dp_name, capability, app_name) or self.is_app_created(capability, app_name):
            is_check_status = False
            print(f"'{capability}'App '{app_name}' has been created, no need to check '{capability}' capability status")
        self.goto_capability(dp_name, capability, ".capability-connectors-container .total-capability", is_check_status)
    
        print(f"Waiting for Flogo app build {app_name} is deployed...")
        if not Util.check_dom_visibility(self.page, self.app_build_rows(app_name).first, 20, 180, True):
            Util.exit_error(f"Flogo app {app_name} is not deployed.", self.page, "flogo_app_deploy.png")
    
        # if capability appBuild has not been set to true, set it to true
        # in flogo_app_build_and_deploy function, the appBuild has not displayed, but now it is displayed, should set appBuild to true
        if ReportYaml.get_capability_info(dp_name, capability, "appBuild") != "true":
            ReportYaml.set_capability_info(dp_name, capability, "appBuild", True)
    
        self.app_build_rows(app_name).first.locator('flogo-app-build-actions button[data-pl-dropdown-role="toggler"]').click()
        print(f"Clicked action menu button for {app_name}")
        self.app_build_rows(app_name).first.locator('flogo-app-build-actions .action-menu button', has_text="Deploy").click()
        print(f"Clicked 'Deploy' from action menu list for {app_name}")
    
        self.page.wait_for_timeout(1000)
        # .app-managed-container is for 1.5 version
        if Util.check_dom_visibility(self.page, self.page.locator('.app-managed-container .deploy-app button', has_text="Deploy App").nth(0), 3, 6):
            print("Deploy App Dialog popup")
            self.page.locator('.app-managed-container .deploy-app button', has_text="Deploy App").nth(0).click()
            print("Clicked 'Deploy App' button from Deploy App Dialog")
            self.flogo_app_build_and_deploy_select_namespace()
    
            self.page.locator('#qaResourceAppDeploy').click()
            print("Clicked 'Deploy App' button")
            print("Check if Flogo app deployed successfully...")
            if Util.check_dom_visibility(self.page, self.page.locator('flogo-tp-pl-icon[icon="pl-icon-critical-error"]'),3, 9):
                Util.exit_error(f"Flogo app '{app_name}' is not deployed.", self.page, "flogo_app_deploy.png")
    
            print("No deploy error, continue waiting for deploy status...")
            if Util.check_dom_visibility(self.page, self.page.locator('.finish-container .step-description', has_text="Successfully deployed App"), 10, 120):
                self.page.locator("#qaDeployedApps").click()
                print("Clicked 'View Deployed App' button, go back to Data Plane detail page")
        else:
            self.page.locator(".pl-modal__footer-right button", has_text="Deploy App Build").wait_for(state="visible")
            print("Dialog 'Deploy App Build' popup")
            self.page.locator("flogo-namespace-picker input").click()
    
            self.page.locator("flogo-namespace-picker .namespace-dropdown li", has_text=dp_name_space).click()
            print(f"Selected Namespace '{dp_name_space}' for {dp_name}")
    
            self.page.locator("#deployName").clear()
            self.page.fill("#deployName", app_name)
            print(f"Clear previous deploy name and Input lower case Deploy Name: {app_name}")
    
            self.page.locator(".pl-modal__footer-right button", has_text="Deploy App Build").click()
            print("Clicked 'Deploy App Build' button")
            self.page.wait_for_timeout(1000)
    
            self.page.locator(self.selector_header_dp_name(), has_text=dp_name).click()
            print(f"Clicked menu navigator Data Plane '{dp_name}', go back to Data Plane detail page")
    
        print(f"Waiting for Flogo app '{app_name}' is deployed...")
        if Util.check_dom_visibility(self.page, self.page.locator(self.selector_app_name_link(), has_text=self.app_name_text(app_name)).first, 10, 120):
            ColorLogger.success(f"Deploy Flogo app '{app_name}' in namespace {dp_name_space} Successfully")
            ReportYaml.set_capability_app(dp_name, capability, app_name)
        else:
            Util.warning_screenshot(f"Deploy Flogo app '{app_name}' in namespace {dp_name_space} may failed.", self.page, "flogo_app_deploy-2.png")
    
    def flogo_app_config(self, dp_name, app_name):
        capability = self.capability
        ColorLogger.info(f"Flogo Config app '{app_name}'...")
        self.goto_app_detail(dp_name, app_name, self.selector_header_app_name())

        if ReportYaml.get_capability_app_info(dp_name, capability, app_name, "endpointPublic") == "true":
            ColorLogger.success(f"In {ENV.TP_AUTO_REPORT_YAML_FILE} file, '{capability}' Endpoints is already Public in DataPlane '{dp_name}'.")
        else:
            if self.page.locator(".no-endpoints", has_text="There are no Endpoints configured for the application").is_visible():
                Util.warning_screenshot(f"There is some error for Flogo app '{app_name}', it has no Endpoints configured.", self.page, "flogo_app_config.png")
                return
    
            # set Endpoint Visibility to Public
            route_resource = ENV.TP_AUTO_GATEWAY_CONTROLLER_FLOGO if ENV.TP_AUTO_INGRESS_OBJECT == "gateway" else ENV.TP_AUTO_INGRESS_CONTROLLER_FLOGO
            self.page.locator(".endpoints-container td.action-button").wait_for(state="visible")
            print("Endpoint action button is loaded.")
            if self.page.locator(".endpoints-container td.action-button button", has_text="Public URL").is_visible():
                ColorLogger.success(f"Flogo app '{app_name}' has set Endpoint Visibility to Public.")
                ReportYaml.set_capability_app_info(dp_name, capability, app_name, "endpointPublic", True)
            else:
                print("No 'Public URL' button, will set Endpoint Visibility to Public")
                self.page.locator(self.selector_header_action_menu()).wait_for(state="visible")
                self.page.locator(self.selector_header_action_menu()).click()
                self.page.locator(self.selector_header_action_menu_item(), has_text="Set Endpoint Visibility").wait_for(state="visible")
                self.page.locator(self.selector_header_action_menu_item(), has_text="Set Endpoint Visibility").click()
                print("Clicked 'Set Endpoint Visibility' menu item")
                if Util.check_dom_visibility(self.page, self.page.locator(self.selector_dialog_header(), has_text="Set Endpoint Visibility"), 2, 4):
                    print("Dialog 'Set Endpoint Visibility' popup")
                    if self.page.locator(".pl-table__row label", has_text=route_resource).is_visible():
                        self.page.locator(".pl-table__row label", has_text=route_resource).click()
                        print(f"Selected '{route_resource}' from Resource Name column")
                        self.page.locator(".pl-table__row label", has_text="Public").click()
                        print("Select 'Public' Visibility")
                        self.page.locator(".pl-modal__footer button", has_text="Save Changes").click()
                        print("Clicked 'Save Changes' button")
                        if Util.wait_for_success_message(self.page, 5) and self.page.locator(".endpoints-container td.action-button button", has_text="Public URL").is_visible():
                            ColorLogger.success(f"Flogo app '{app_name}' has set Endpoint Visibility to Public.")
                            ReportYaml.set_capability_app_info(dp_name, capability, app_name, "endpointPublic", True)
                    else:
                        self.page.locator(".pl-modal__footer button", has_text="Cancel").click()
                        Util.warning_screenshot(f"Not able to set Endpoint Visibility to Public, '{route_resource}' is not available.", self.page, "flogo_app_config-endpoint.png")
                elif Util.check_dom_visibility(self.page, self.page.locator(self.selector_dialog_header(), has_text="Update Endpoint visibility to Public"), 2, 4):
                    print("Dialog 'Update Endpoint visibility to Public' popup")
                    if self.page.locator(".capability-table-row-details label", has_text=route_resource).is_visible():
                        self.page.locator(".capability-table-row-details label", has_text=route_resource).click()
                        print(f"Selected '{route_resource}' from Resource Name column")
                        self.page.locator("button", has_text="Update Endpoint visibility to Public").click()
                        print("Clicked 'Update Endpoint visibility to Public' button")
                        if Util.wait_for_success_message(self.page, 5) and self.page.locator(".endpoints-container td.action-button button", has_text="Public URL").is_visible():
                            ColorLogger.success(f"Flogo app '{app_name}' has set Endpoint Visibility to Public.")
                            ReportYaml.set_capability_app_info(dp_name, capability, app_name, "endpointPublic", True)
                    else:
                        self.page.locator(".pl-modal__footer-right button", has_text="Cancel").click()
                        Util.warning_screenshot(f"Not able to set Endpoint Visibility to Public, '{route_resource}' is not available.", self.page, "flogo_app_config-endpoint.png")
    
        if ReportYaml.get_capability_app_info(dp_name, capability, app_name, "enableTrace") == "true":
            ColorLogger.success(f"In {ENV.TP_AUTO_REPORT_YAML_FILE} file, '{capability}' Trace is already Enabled in DataPlane '{dp_name}'.")
        else:
            # set Engine Variables, FLOGO_OTEL_TRACE to true
            print("Navigating to 'Engine Variables' tab menu")
            self.page.locator(".pl-primarynav__menu .pl-primarynav__item", has_text="Environmental Controls").click()
            print("Clicked 'Environmental Controls' tab menu")
            self.page.wait_for_timeout(1000)
            self.page.locator(".environment-container .left-navigation li a", has_text="Engine Variables").wait_for(state="visible")
            self.page.locator(".environment-container .left-navigation li a", has_text="Engine Variables").click()
            self.page.wait_for_timeout(1000)
            print("Clicked 'Engine Variables' left side menu")
            self.page.locator(".appVars-table tr.pl-table__row", has=self.page.locator("td", has_text="FLOGO_OTEL_TRACE")).wait_for(state="visible")
            flogo_otel_trace_selector = self.page.locator(".appVars-table tr.pl-table__row", has=self.page.locator("td", has_text="FLOGO_OTEL_TRACE")).locator("select")
            if flogo_otel_trace_selector.input_value() == "true":
                ColorLogger.success("FLOGO_OTEL_TRACE is already set to true.")
                ReportYaml.set_capability_app_info(dp_name, capability, app_name, "enableTrace", True)
            else:
                flogo_otel_trace_selector.select_option(label="true")
                print("Set FLOGO_OTEL_TRACE to true")
                self.page.locator("button.update-button", has_text="Push Updates").click()
                print("Clicked 'Push Updates' button")
                if Util.wait_for_success_message(self.page, 5):
                    ColorLogger.success("Set FLOGO_OTEL_TRACE to true successfully.")
                    ReportYaml.set_capability_app_info(dp_name, capability, app_name, "enableTrace", True)

    def flogo_app_start(self, dp_name, app_name):
        capability = self.capability
        if ReportYaml.get_capability_app_info(dp_name, capability, app_name, "status") == "Running" or self.is_app_running(dp_name, capability, app_name):
            ColorLogger.success(f"In {ENV.TP_AUTO_REPORT_YAML_FILE} file, '{capability}' App '{app_name}' is Running in DataPlane '{dp_name}'.")
            return
        ColorLogger.info(f"Flogo Start app '{app_name}'...")
        self.goto_app_detail(dp_name, app_name, self.selector_header_app_name())

        print("Waiting to see if app status is Running...")
        if self.get_app_instance_number() > 0:
            ColorLogger.success(f"Flogo app '{app_name}' is already running.")
            ReportYaml.set_capability_app_info(dp_name, capability, app_name, "status", "Running")
        else:
            self.page.locator(self.selector_header_app_action_btn(), has_text="Start").click()
            print("Clicked 'Start' app button")
    
            print(f"Waiting for app '{app_name}' status is Running...")
            if Util.check_dom_visibility(self.page, self.page.locator(self.selector_header_app_action_btn(), has_text="Stop"), 15, 180, True):
                # PCP-25468: POLL, do not read once. The Stop button appearing is an immediate
                # reaction to the click, not evidence the app started - see
                # PageObjectGlobal.wait_for_app_status_running for the measured case.
                app_status = self.wait_for_app_status_running(app_name)
                if self.app_status_is_running(app_status):
                    ColorLogger.success(f"Flogo app '{app_name}' status is '{app_status}' now.")
                else:
                    Util.warning_screenshot(
                        f"Flogo app '{app_name}' did not reach 'Running': status is '{app_status}'.",
                        self.page, "flogo_app_start.png")
                # Recorded either way: a report that stays silent on failure cannot tell a later
                # reader "the step never ran" from "the step ran and the app was Stopped".
                ReportYaml.set_capability_app_info(dp_name, capability, app_name, "status", app_status)
            else:
                Util.warning_screenshot(f"Wait too long to scale Flogo app '{app_name}'.", self.page, "flogo_app_start.png")
    
    def flogo_app_test_endpoint(self, dp_name, app_name):
        capability = self.capability
        if ReportYaml.get_capability_app_info(dp_name, capability, app_name, "testedEndpoint") == "true":
            ColorLogger.success(f"In {ENV.TP_AUTO_REPORT_YAML_FILE} file, has tested '{capability}' App '{app_name}' endpoint in DataPlane '{dp_name}'.")
            return
        ColorLogger.info(f"Flogo Test app endpoint '{app_name}'...")
        self.goto_app_detail(dp_name, app_name, self.selector_header_app_name())

        print("Navigating to 'Endpoints' tab menu")
        self.page.locator(".pl-primarynav__menu .pl-primarynav__item", has_text="Endpoints").click()
    
        print("Check if 'Test' button is visible...")
        self.page.locator(".endpoints-container td.action-button").wait_for(state="visible")
        print("Endpoint action button is loaded.")

        if self.get_app_instance_number() == 0:
            app_status = self.get_app_status()
            Util.warning_screenshot(f"Current {capability} app '{app_name}' status is not Running, it is {app_status}, will skip test app endpoint.", self.page, "flogo_app_test_endpoint.png")
            return

        if self.page.locator(".endpoints-container td.action-button a", has_text="Test").is_visible():
            with self.page.context.expect_page() as new_page_info:
                self.page.locator(".endpoints-container td.action-button a", has_text="Test").click()
                print("Clicked 'Test' button")
    
            new_page = new_page_info.value
            print("New window detected and captured.")
    
            print("Waiting for Swagger page loaded.")
            new_page.wait_for_load_state()
    
            print(f"Waiting for Swagger title '{app_name}' to be displayed.")
            if Util.check_dom_visibility(new_page, new_page.locator("h2.title", has_text=app_name), 5, 15, True):
                new_page.locator("h2.title", has_text=app_name).wait_for(state="visible")
                print(f"The Swagger title '{app_name}' is displayed.")
    
                new_page.locator("#operations-default-get_flogo .opblock-summary-control").click()
                print("Clicked '/flogo' path, expand API details")
    
                new_page.locator("#operations-default-get_flogo button", has_text="Try it out").click()
                print("Clicked 'Try it out' button")
                new_page.locator("#operations-default-get_flogo button", has_text="Execute").click()
                print("Clicked 'Execute' button")
                new_page.close()
                print("Closed Swagger page")
                ColorLogger.success(f"Test Flogo app '{app_name}', endpoint '/flogo'")
                ReportYaml.set_capability_app_info(dp_name, capability, app_name, "testedEndpoint", True)
            else:
                Util.warning_screenshot(f"Swagger page is not loaded, title '{app_name}' is not displayed.", new_page, "flogo_app_test_endpoint.png")
        else:
            Util.warning_screenshot(f"'Test' button is not visible in Flogo app {app_name}, need to config it and start app.", self.page, "flogo_app_test_endpoint.png")
