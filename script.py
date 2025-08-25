
import streamlit as st
import base64
import io
import json
import re
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, BooleanObject, NumberObject, TextStringObject, DictionaryObject, ArrayObject
import openai
from collections import defaultdict
import time

st.set_page_config(page_title="Mayacode PDF Form Filler", layout="wide")


# API key handling
api_key = 'io-v2-eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJvd25lciI6IjZmNTIwMTE3LTY4YmQtNDk3MC05YzExLThmMjMwODBlZTk3ZiIsImV4cCI6NDkwNTU1Nzk5NH0.JEzj8-x3o2e7eLWXlW196UWgdRWqYlgcl3_l92gIMt3atDHZIWXiuCwJtdR9LAg5Rul2Nd48N71jeAiOPdGOkw'
if api_key:
    client = openai.OpenAI(
        api_key=api_key,
        base_url="https://api.intelligence.io.solutions/api/v1/"
    )

uploaded_file = st.file_uploader("Upload your German fillable PDF", type="pdf")

def extract_comprehensive_fields(reader):
    """
    Extract ALL form fields using multiple methods:
    1. get_fields() - Gets parent field objects and groups
    2. Page annotations - Gets individual widget annotations 
    3. Field hierarchy analysis - Analyzes parent-child relationships
    """
    
    all_fields = {}
    field_hierarchy = {}
    individual_widgets = {}
    
    # Method 1: Extract from get_fields() - Parent objects and field groups
    try:
        fields_dict = reader.get_fields()
        if fields_dict:
            st.info(f"📋 Found {len(fields_dict)} parent fields via get_fields()")
            for field_name, field_obj in fields_dict.items():
                
                field_type = safe_get_attribute(field_obj, '/FT', 'unknown')
                field_value = safe_get_attribute(field_obj, '/V', '')
                kids = safe_get_attribute(field_obj, '/Kids', [])
                
                # Convert pypdf objects to strings
                if hasattr(field_type, '__str__'):
                    field_type = str(field_type)
                if hasattr(field_value, '__str__'):
                    field_value = str(field_value)
                
                all_fields[field_name] = {
                    'name': field_name,
                    'type': field_type,
                    'value': field_value,
                    'source': 'get_fields',
                    'kids': kids,
                    'is_parent': len(kids) > 0 if kids else False
                }
                
                # If this field has kids, it's likely a radio button group
                if kids and len(kids) > 0:
                    field_hierarchy[field_name] = {
                        'parent': field_name,
                        'children': [],
                        'type': 'radio_group' if field_type == '/Btn' else 'group'
                    }
    except Exception as e:
        st.warning(f"Error extracting parent fields: {e}")
    
    # Method 2: Extract from page annotations - Individual widgets
    widget_count = 0
    for page_num, page in enumerate(reader.pages):
        try:
            if '/Annots' in page:
                annotations = page['/Annots']
                for annot_ref in annotations:
                    try:
                        annot = annot_ref.get_object()
                        if safe_get_attribute(annot, '/Subtype') == '/Widget':
                            widget_count += 1
                            
                            # Get widget properties
                            widget_name = safe_get_attribute(annot, '/T')
                            widget_type = safe_get_attribute(annot, '/FT')
                            widget_value = safe_get_attribute(annot, '/V', '/Off')
                            widget_parent = safe_get_attribute(annot, '/Parent')
                            
                            # Convert to strings
                            if hasattr(widget_type, '__str__'):
                                widget_type = str(widget_type)
                            if hasattr(widget_value, '__str__'):
                                widget_value = str(widget_value)
                            
                            # Get parent name if widget doesn't have its own name
                            if not widget_name and widget_parent:
                                try:
                                    parent_obj = widget_parent.get_object() if hasattr(widget_parent, 'get_object') else widget_parent
                                    widget_name = safe_get_attribute(parent_obj, '/T')
                                except:
                                    pass
                            
                            if widget_name:
                                # Create unique key for individual widgets
                                widget_key = f"{widget_name}_widget_{widget_count}"
                                
                                individual_widgets[widget_key] = {
                                    'name': widget_name,
                                    'original_name': widget_name,
                                    'widget_key': widget_key,
                                    'type': widget_type,
                                    'value': widget_value,
                                    'page': page_num,
                                    'source': 'annotation',
                                    'annotation_ref': annot_ref,
                                    'annotation_obj': annot
                                }
                                
                                # Track parent-child relationships
                                if widget_parent:
                                    try:
                                        parent_obj = widget_parent.get_object() if hasattr(widget_parent, 'get_object') else widget_parent
                                        parent_name = safe_get_attribute(parent_obj, '/T')
                                        if parent_name:
                                            if parent_name not in field_hierarchy:
                                                field_hierarchy[parent_name] = {
                                                    'parent': parent_name,
                                                    'children': [],
                                                    'type': 'radio_group' if widget_type == '/Btn' else 'group'
                                                }
                                            field_hierarchy[parent_name]['children'].append(widget_key)
                                    except:
                                        pass
                                        
                    except Exception as e:
                        continue
        except Exception as e:
            continue
    
    st.info(f"📋 Found {widget_count} individual widgets via page annotations")
    
    return all_fields, field_hierarchy, individual_widgets

def safe_get_attribute(obj, key, default=None):
    """Safely get attribute from any PDF object type."""
    try:
        if isinstance(obj, DictionaryObject):
            return obj.get(key, default)
        elif hasattr(obj, 'get') and callable(getattr(obj, 'get')):
            return obj.get(key, default)
        elif isinstance(obj, (TextStringObject, str)):
            if key == '/V':
                return str(obj) if obj else default
            return default
        elif isinstance(obj, NameObject):
            if key == '/V':
                return str(obj) if obj else default
            return default
        elif hasattr(obj, '__getitem__'):
            try:
                return obj[key] if key in obj else default
            except (KeyError, TypeError):
                return default
        else:
            return default
    except Exception:
        return default

def analyze_field_relationships(all_fields, field_hierarchy, individual_widgets):
    """
    Analyze field relationships to properly categorize radio groups vs individual checkboxes
    """
    
    radio_groups = {}
    checkbox_groups = {}
    individual_fields = {}
    
    # Process hierarchical relationships
    for parent_name, hierarchy_info in field_hierarchy.items():
        children = hierarchy_info['children']
        
        if len(children) > 1:
            # Multiple children - likely a radio button group or checkbox group
            group_type = hierarchy_info['type']
            
            # Determine if it's radio buttons or checkboxes based on context
            is_radio_group = False
            parent_field = all_fields.get(parent_name, {})
            
            # Check for radio button indicators in field name
            radio_indicators = ['gender', 'geschlecht', 'marital', 'familienstand', 'status', 'civil']
            checkbox_indicators = ['vuln', 'physical', 'mental', 'körperlich', 'seelisch', 'intellectual']
            
            field_name_lower = parent_name.lower()
            
            if any(indicator in field_name_lower for indicator in radio_indicators):
                is_radio_group = True
            elif any(indicator in field_name_lower for indicator in checkbox_indicators):
                is_radio_group = False
            elif group_type == 'radio_group':
                is_radio_group = True
            
            if is_radio_group:
                radio_groups[parent_name] = {
                    'parent_name': parent_name,
                    'type': 'radio_group',
                    'children': []
                }
                for child_key in children:
                    if child_key in individual_widgets:
                        radio_groups[parent_name]['children'].append(individual_widgets[child_key])
            else:
                checkbox_groups[parent_name] = {
                    'parent_name': parent_name,
                    'type': 'checkbox_group', 
                    'children': []
                }
                for child_key in children:
                    if child_key in individual_widgets:
                        checkbox_groups[parent_name]['children'].append(individual_widgets[child_key])
        
        elif len(children) == 1:
            # Single child - treat as individual field
            child_key = children[0]
            if child_key in individual_widgets:
                widget = individual_widgets[child_key]
                individual_fields[widget['name']] = widget
    
    # Process widgets that don't have parent relationships (individual checkboxes)
    for widget_key, widget in individual_widgets.items():
        widget_name = widget['name']
        # Check if this widget is already in a group
        is_in_group = False
        
        for group in list(radio_groups.values()) + list(checkbox_groups.values()):
            if any(child['widget_key'] == widget_key for child in group['children']):
                is_in_group = True
                break
        
        if not is_in_group:
            individual_fields[widget_name] = widget
    
    # Process parent fields that don't have widget children (standalone fields)
    for field_name, field_data in all_fields.items():
        if field_name not in field_hierarchy and field_data['type'] != 'unknown':
            individual_fields[field_name] = field_data
    
    return radio_groups, checkbox_groups, individual_fields

def update_checkbox_comprehensive(writer, field_name, value, widget_info=None):
    """
    Comprehensive checkbox updating using multiple methods
    """
    success_methods = []
    
    # Method 1: Update via page annotations (most reliable)
    try:
        for page in writer.pages:
            if '/Annots' in page:
                for annot_ref in page['/Annots']:
                    try:
                        annot = annot_ref.get_object()
                        if (safe_get_attribute(annot, '/Subtype') == '/Widget' and 
                            safe_get_attribute(annot, '/T') == field_name):
                            
                            if isinstance(value, bool):
                                if value:
                                    # Try multiple "checked" values
                                    for check_value in ['/Yes', '/On', '/1', '/True']:
                                        try:
                                            annot.update({
                                                NameObject('/V'): NameObject(check_value),
                                                NameObject('/AS'): NameObject(check_value)
                                            })
                                            success_methods.append(f"annotation_{check_value}")
                                            break
                                        except:
                                            continue
                                else:
                                    annot.update({
                                        NameObject('/V'): NameObject('/Off'),
                                        NameObject('/AS'): NameObject('/Off')
                                    })
                                    success_methods.append("annotation_off")
                            else:
                                # Text value
                                annot.update({
                                    NameObject('/V'): TextStringObject(str(value))
                                })
                                success_methods.append("annotation_text")
                    except Exception:
                        continue
    except Exception:
        pass
    
    # Method 2: Update using widget info if provided
    if widget_info and 'annotation_obj' in widget_info:
        try:
            annot = widget_info['annotation_obj']
            if isinstance(value, bool):
                if value:
                    for check_value in ['/Yes', '/On', '/1']:
                        try:
                            annot.update({
                                NameObject('/V'): NameObject(check_value),
                                NameObject('/AS'): NameObject(check_value)
                            })
                            success_methods.append(f"widget_{check_value}")
                            break
                        except:
                            continue
                else:
                    annot.update({
                        NameObject('/V'): NameObject('/Off'),
                        NameObject('/AS'): NameObject('/Off')
                    })
                    success_methods.append("widget_off")
        except Exception:
            pass
    
    # Method 3: Try pypdf's built-in update method (as fallback)
    try:
        if isinstance(value, bool):
            field_value = "Yes" if value else "Off"
        else:
            field_value = str(value)
        
        writer.update_page_form_field_values(
            None, {field_name: field_value}, auto_regenerate=False
        )
        success_methods.append("pypdf_builtin")
    except Exception:
        pass
    
    return len(success_methods) > 0, success_methods

def safe_openai_call(client, prompt, max_retries=3):
    """Enhanced OpenAI call with comprehensive error handling."""
    for attempt in range(max_retries):
        try:
            response = client.chat.completions.create(
                model="meta-llama/Llama-3.3-70B-Instruct",
                messages=[
                    {"role": "system", "content": "You are a German to English translator. Return only valid JSON."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.1,
                max_tokens=10000
            )
            
            if not response or not response.choices:
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                return None, "Empty response after retries"
            
            content = response.choices[0].message.content
            if not content or content.strip() == "":
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                return None, "Empty content after retries"
            
            # Clean JSON
            content = content.strip()
            if content.startswith("```json"):
                content = content[7:-3].strip()
            elif content.startswith("```"):
                content = content[3:-3].strip()
            
            try:
                result = json.loads(content)
                return result, None
            except json.JSONDecodeError as e:
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                return None, f"JSON parsing failed: {e}"
                
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            return None, f"API error: {e}"
    
    return None, "All attempts failed"

def create_fallback_translation(radio_groups, checkbox_groups, individual_fields):
    """Create fallback translation when OpenAI fails."""
    translations = {
        'gender': 'Gender', 'geschlecht': 'Gender',
        'marital': 'Marital Status', 'familienstand': 'Marital Status',
        'name': 'Name', 'vorname': 'First Name', 'nachname': 'Last Name',
        'physical': 'Physical', 'körperlich': 'Physical Disability',
        'mental': 'Mental', 'seelisch': 'Mental/Emotional Disability',
        'intellectual': 'Intellectual', 'geistig': 'Intellectual Disability',
        'alleinerziehende': 'Single Parent', 'single': 'Single Parent',
        'schwanger': 'Pregnant', 'pregnant': 'Pregnant',
        'über': 'Over 65 Years', 'older': 'Over 65 Years',
        'verlust': 'Loss of Family Members', 'loss': 'Loss of Family Members'
    }
    
    def translate_name(name):
        if not name:
            return name
        name_lower = name.lower()
        for german, english in translations.items():
            if german in name_lower:
                return english
        # Fallback: capitalize first letter
        return name.replace('_', ' ').title()
    
    result = {"radio_groups": {}, "checkbox_groups": {}, "individual_fields": []}
    
    # Translate radio groups
    for group_name, group_data in radio_groups.items():
        children = []
        for child in group_data['children']:
            children.append({
                "original_name": child['name'],
                "widget_key": child['widget_key'],
                "translated_label": translate_name(child['name'])
            })
        
        result["radio_groups"][group_name] = {
            "translated_label": translate_name(group_name),
            "children": children
        }
    
    # Translate checkbox groups
    for group_name, group_data in checkbox_groups.items():
        children = []
        for child in group_data['children']:
            children.append({
                "original_name": child['name'],
                "widget_key": child['widget_key'],
                "translated_label": translate_name(child['name'])
            })
        
        result["checkbox_groups"][group_name] = {
            "translated_label": translate_name(group_name),
            "children": children
        }
    
    # Translate individual fields
    for field_name, field_data in individual_fields.items():
        result["individual_fields"].append({
            "original_name": field_name,
            "translated_label": translate_name(field_name),
            "type": "text" if field_data.get('type') == '/Tx' else ("checkbox" if field_data.get('type') == '/Btn' else "other"),
            "widget_key": field_data.get('widget_key', field_name)
        })
    
    return result

def set_need_appearances(writer):
    """Set NeedAppearances flag for proper field visibility."""
    try:
        if "/AcroForm" not in writer._root_object:
            writer._root_object[NameObject("/AcroForm")] = DictionaryObject()
        
        writer._root_object["/AcroForm"][NameObject("/NeedAppearances")] = BooleanObject(True)
        return True
    except Exception as e:
        st.error(f"Error setting NeedAppearances: {e}")
        return False

def clean_appearance_streams(writer):
    """Remove problematic appearance streams."""
    cleaned_count = 0
    try:
        for page in writer.pages:
            if '/Annots' in page:
                for annot_ref in page['/Annots']:
                    try:
                        annot = annot_ref.get_object()
                        if '/AP' in annot and isinstance(annot['/AP'], TextStringObject):
                            del annot['/AP']
                            cleaned_count += 1
                    except:
                        continue
    except Exception as e:
        st.warning(f"Error cleaning appearance streams: {e}")
    
    if cleaned_count > 0:
        st.info(f"🧹 Cleaned {cleaned_count} problematic appearance streams")
    
    return writer

if uploaded_file and api_key:
    # Display original PDF
    col1, col2 = st.columns(2)
    with col1:
        st.subheader("Original PDF")
        file_content = uploaded_file.read()
        base64_pdf = base64.b64encode(file_content).decode("utf-8")
        pdf_display = f'<iframe src="data:application/pdf;base64,{base64_pdf}" width="100%" height="1000" type="application/pdf"></iframe>'
        st.markdown(pdf_display, unsafe_allow_html=True)

    try:
        # Process PDF with comprehensive field extraction
        pdf_buffer = io.BytesIO(file_content)
        reader = PdfReader(pdf_buffer)
        
        st.info("🔍 **Step 1: Comprehensive field extraction...**")
        all_fields, field_hierarchy, individual_widgets = extract_comprehensive_fields(reader)
        
        st.info("🧠 **Step 2: Analyzing field relationships...**") 
        radio_groups, checkbox_groups, individual_fields = analyze_field_relationships(
            all_fields, field_hierarchy, individual_widgets
        )
        
        # Display detailed analysis
        with st.expander("🔍 Detailed Field Analysis", expanded=True):
            st.write(f"**📊 Field Extraction Summary:**")
            st.write(f"- Parent fields (get_fields): {len(all_fields)}")
            st.write(f"- Individual widgets (annotations): {len(individual_widgets)}")
            st.write(f"- Field hierarchies detected: {len(field_hierarchy)}")
            
            st.write(f"**📋 Field Classification:**")
            st.write(f"- Radio button groups: {len(radio_groups)}")
            st.write(f"- Checkbox groups: {len(checkbox_groups)}")
            st.write(f"- Individual fields: {len(individual_fields)}")
            
            # Show radio groups
            if radio_groups:
                st.write("**🔘 Radio Button Groups (select one):**")
                for group_name, group_data in radio_groups.items():
                    st.write(f"- **{group_name}**: {len(group_data['children'])} options")
                    for child in group_data['children'][:3]:  # Show first 3
                        st.write(f"  - {child['name']}")
            
            # Show checkbox groups
            if checkbox_groups:
                st.write("**☑️ Checkbox Groups (select multiple):**")
                for group_name, group_data in checkbox_groups.items():
                    st.write(f"- **{group_name}**: {len(group_data['children'])} options")
                    for child in group_data['children'][:3]:  # Show first 3
                        st.write(f"  - {child['name']}")
            
            # Show individual fields
            if individual_fields:
                st.write(f"**📝 Individual Fields:**")
                for field_name, field_data in list(individual_fields.items())[:5]:  # Show first 5
                    st.write(f"- {field_name} ({field_data.get('type', 'unknown')})")
        
        # Extract text for translation context
        try:
            all_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception:
            all_text = "Text extraction failed"
        
        # Create enhanced translation prompt
        prompt_parts = [
            "Translate this German PDF form to English. Return valid JSON only.",
            f"Context: {all_text[:1000]}...",
            "",
            "RADIO BUTTON GROUPS (mutually exclusive - select one):"
        ]
        
        for group_name, group_data in radio_groups.items():
            prompt_parts.append(f"Group: {group_name}")
            for child in group_data['children']:
                prompt_parts.append(f"  - {child['name']}")
        
        prompt_parts.append("\nCHECKBOX GROUPS (multiple selection allowed):")
        for group_name, group_data in checkbox_groups.items():
            prompt_parts.append(f"Group: {group_name}")
            for child in group_data['children']:
                prompt_parts.append(f"  - {child['name']}")
        
        prompt_parts.append("\nINDIVIDUAL FIELDS:")
        for field_name in individual_fields.keys():
            prompt_parts.append(f"  - {field_name}")
        
        prompt = "\n".join(prompt_parts)
        prompt += '''

Return this JSON format:
{
  "radio_groups": {
    "GroupName": {
      "translated_label": "English Group Label",
      "children": [
        {"original_name": "field_name", "widget_key": "field_widget_1", "translated_label": "English Label"}
      ]
    }
  },
  "checkbox_groups": {
    "GroupName": {
      "translated_label": "English Group Label", 
      "children": [
        {"original_name": "field_name", "widget_key": "field_widget_1", "translated_label": "English Label"}
      ]
    }
  },
  "individual_fields": [
    {"original_name": "field_name", "widget_key": "field_name", "translated_label": "English Label", "type": "text/checkbox/other"}
  ]
}'''
        
        # Attempt translation
        with st.spinner("🌐 **Step 3: Translating field labels...**"):
            translation_result, error_msg = safe_openai_call(client, prompt)
            
            if translation_result is None:
                st.error(f"OpenAI translation failed: {error_msg}")
                st.warning("🔄 Using fallback translation...")
                translation_result = create_fallback_translation(radio_groups, checkbox_groups, individual_fields)
                st.info("✅ Fallback translation created successfully!")

        # Display comprehensive translated form
        with col2:
            st.subheader("Comprehensive Translated Form")
            
            with st.form(key="comprehensive_form"):
                user_inputs = {}
                field_widget_map = {}  # Map UI keys to widget info
                
                # Handle radio button groups
                for group_name, group_data in translation_result.get("radio_groups", {}).items():
                    group_label = group_data.get("translated_label", group_name)
                    st.markdown(f"**🔘 {group_label}** *(select one)*")
                    
                    options = []
                    option_keys = []
                    
                    for child in group_data.get("children", []):
                        child_label = child.get("translated_label", child["original_name"])
                        options.append(child_label)
                        option_keys.append(child["original_name"])
                    
                    if options:
                        selected_idx = st.radio(
                            f"Choose one option for {group_label}:",
                            range(len(options)),
                            format_func=lambda x: options[x],
                            key=f"radio_{group_name}",
                            index=None
                        )
                        
                        # Set values for all radio buttons in group
                        for i, child in enumerate(group_data.get("children", [])):
                            field_name = child["original_name"]
                            widget_key = child.get("widget_key", field_name)
                            user_inputs[field_name] = (i == selected_idx)
                            
                            # Map to widget info for updating
                            if widget_key in individual_widgets:
                                field_widget_map[field_name] = individual_widgets[widget_key]
                    
                    st.markdown("---")
                
                # Handle checkbox groups
                for group_name, group_data in translation_result.get("checkbox_groups", {}).items():
                    group_label = group_data.get("translated_label", group_name)
                    st.markdown(f"**☑️ {group_label}** *(select all that apply)*")
                    
                    for child in group_data.get("children", []):
                        child_label = child.get("translated_label", child["original_name"])
                        field_name = child["original_name"]
                        widget_key = child.get("widget_key", field_name)
                        
                        user_inputs[field_name] = st.checkbox(
                            child_label,
                            key=f"chk_{widget_key}"
                        )
                        
                        # Map to widget info
                        if widget_key in individual_widgets:
                            field_widget_map[field_name] = individual_widgets[widget_key]
                    
                    st.markdown("---")
                
                # Handle individual fields
                for field_data in translation_result.get("individual_fields", []):
                    field_name = field_data["original_name"]
                    label = field_data.get("translated_label", field_name)
                    field_type = field_data.get("type", "text")
                    widget_key = field_data.get("widget_key", field_name)
                    
                    if field_type == "text":
                        user_inputs[field_name] = st.text_input(label, key=f"txt_{widget_key}")
                    elif field_type == "checkbox":
                        user_inputs[field_name] = st.checkbox(label, key=f"chk_{widget_key}")
                    else:
                        user_inputs[field_name] = st.text_input(f"{label} (Other)", key=f"other_{widget_key}")
                    
                    # Map to widget info
                    if widget_key in individual_widgets:
                        field_widget_map[field_name] = individual_widgets[widget_key]
                
                submitted = st.form_submit_button("Fill PDF (Comprehensive Fix)")
            
            if submitted:
                try:
                    st.info("🚀 **Step 4: Applying comprehensive PDF updates...**")
                    
                    # Create writer with error-resistant approach
                    pdf_buffer.seek(0)
                    reader = PdfReader(pdf_buffer)
                    writer = PdfWriter()
                    
                    # Clone document safely
                    try:
                        writer.clone_reader_document_root(reader)
                        st.success("✅ Document root cloned successfully")
                    except Exception as e:
                        st.warning(f"⚠️ Could not clone document root: {e}")
                        for page in reader.pages:
                            writer.add_page(page)
                        st.info("📄 Added pages manually as fallback")
                    
                    # Ensure pages exist
                    if not writer.pages:
                        for page in reader.pages:
                            writer.add_page(page)
                    
                    # Clean appearance streams
                    writer = clean_appearance_streams(writer)
                    
                    # Set NeedAppearances flag
                    set_need_appearances(writer)
                    
                    # Update fields with comprehensive method
                    successful_updates = []
                    failed_updates = []
                    
                    for field_name, value in user_inputs.items():
                        if value is not None and value != "":  # Only process non-empty values
                            widget_info = field_widget_map.get(field_name)
                            
                            success, methods = update_checkbox_comprehensive(
                                writer, field_name, value, widget_info
                            )
                            
                            if success:
                                successful_updates.append(f"{field_name}: {value} (via {', '.join(methods)})")
                            else:
                                failed_updates.append(f"{field_name}: {value}")
                    
                    # Generate output
                    output_stream = io.BytesIO()
                    writer.write(output_stream)
                    output_stream.seek(0)
                    
                    st.success(f"✅ **PDF processed successfully!**")
                    st.write(f"**✅ Successful updates ({len(successful_updates)}):**")
                    for update in successful_updates:
                        st.write(f"  - {update}")
                    
                    if failed_updates:
                        st.warning(f"**⚠️ Failed updates ({len(failed_updates)}):**")
                        for update in failed_updates:
                            st.write(f"  - {update}")
                        st.info("💡 Failed updates may still work in some PDF viewers")
                    
                    st.download_button(
                        label="📥 Download Comprehensive Fixed PDF",
                        data=output_stream.getvalue(),
                        file_name="comprehensive_fixed_form.pdf",
                        mime="application/pdf"
                    )
                    
                    # Show preview
                    st.subheader("📄 Filled PDF Preview")
                    filled_base64 = base64.b64encode(output_stream.getvalue()).decode("utf-8")
                    filled_display = f'<iframe src="data:application/pdf;base64,{filled_base64}" width="100%" height="1000" type="application/pdf"></iframe>'
                    st.markdown(filled_display, unsafe_allow_html=True)
                    
                except Exception as e:
                    st.error(f"❌ Error during PDF processing: {e}")
                    import traceback
                    st.code(traceback.format_exc())

    except Exception as e:
        st.error(f"❌ Error processing PDF: {e}")
        import traceback
        st.code(traceback.format_exc())

else:
    st.info("📋 Please upload a PDF and enter your OpenAI API key to begin.")

# Comprehensive debugging section
with st.expander("🔧 Comprehensive Fix Debug Info"):
    st.write("**🎯 Issues Fixed:**")
    st.write("1. **Individual Checkbox Updates**: Multiple update methods ensure checkbox values are set")
    st.write("2. **Radio Button Groups**: Proper detection of mutually exclusive options")
    st.write("3. **Field Hierarchy**: Analyzes parent-child relationships correctly")
    st.write("4. **Comprehensive Extraction**: Uses both get_fields() and page annotations")
    st.write("5. **Field Name Matching**: Maps UI controls to actual PDF field names")
    st.write("6. **Multiple Update Methods**: Tries annotation, widget, and pypdf methods")
    
    st.write("**🔍 Field Detection Methods:**")
    st.write("- `get_fields()`: Extracts parent field objects and radio button groups")
    st.write("- `page['/Annots']`: Gets individual widget annotations for each checkbox")
    st.write("- Hierarchy analysis: Determines parent-child relationships")
    st.write("- Context analysis: Uses field names to determine radio vs checkbox groups")
    
    st.write("**⚙️ Update Methods (tried in order):**")
    st.write("1. **Annotation Update**: Direct annotation object manipulation")
    st.write("2. **Widget Update**: Using widget information from field extraction") 
    st.write("3. **PyPDF Built-in**: Falls back to pypdf's update_page_form_field_values")
    
    st.write("**🎨 UI Control Logic:**")
    st.write("- **Radio buttons**: For mutually exclusive groups (Gender, Marital Status)")
    st.write("- **Checkbox groups**: For multiple selection groups (Vulnerabilities)")
    st.write("- **Individual checkboxes**: For standalone yes/no options")
    
    if uploaded_file:
        st.write("**📊 Current Session Results:**")
        if 'radio_groups' in locals():
            st.write(f"- Radio button groups detected: {len(radio_groups)}")
            for group_name in radio_groups.keys():
                st.write(f"  - {group_name}")
        if 'checkbox_groups' in locals():
            st.write(f"- Checkbox groups detected: {len(checkbox_groups)}")
            for group_name in checkbox_groups.keys():
                st.write(f"  - {group_name}")
        if 'individual_fields' in locals():
            st.write(f"- Individual fields detected: {len(individual_fields)}")
    
    st.write("**✅ Success Indicators:**")
    st.write("- All checkboxes show success messages with update methods used")
    st.write("- Radio button groups display multiple selectable options")
    st.write("- Field names in German are properly translated to English")
    st.write("- PDF opens correctly in viewers with fields properly filled")
