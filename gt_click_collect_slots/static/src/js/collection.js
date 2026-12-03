/** @odoo-module **/
import { Component, proxy, useProps, xml } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

class CollectionInput extends Component {
    props = useProps(standardFieldProps);
    static template = xml`<div class="gt-collection-input">
        <label class="form-label" for="gt-collection-code">Customer collection code</label>
        <input id="gt-collection-code" class="form-control mb-3" type="password"
            inputmode="numeric" pattern="[0-9]{6}" maxlength="6" autocomplete="off"
            autocorrect="off" autocapitalize="off" spellcheck="false"
            t-att-value="this.state.code" t-on-input="this.onInput" t-att-disabled="this.state.busy"/>
        <p class="text-muted">Ask the customer for the code in their current collection email.</p>
        <button type="button" class="btn btn-primary" t-att-disabled="this.state.busy || this.state.code.length !== 6"
            t-on-click="this.collect">Verify and Collect</button>
        <p role="status" class="mt-3" t-out="this.state.message"/>
    </div>`;
    setup() {
        this.orm = useService("orm");
        this.state = proxy({ code: "", busy: false, message: "" });
    }
    onInput(event) {
        this.state.code = event.target.value;
    }
    async collect() {
        if (this.state.busy || !/^[0-9]{6}$/.test(this.state.code)) {
            return;
        }
        const code = this.state.code;
        this.state.code = "";
        this.state.busy = true;
        try {
            if (!this.props.record.resId) {
                await this.props.record.save();
            }
            await this.orm.call("gt.pickup.collect.wizard", "action_verify_collect", [[this.props.record.resId], code]);
            await this.props.record.load();
            this.state.message = this.props.record.data.result_message;
        } finally {
            this.state.busy = false;
        }
    }
}
registry.category("fields").add("gt_collection_input", { component: CollectionInput, supportedTypes: ["char"] });
