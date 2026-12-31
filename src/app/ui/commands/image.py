import numpy as np
import tempfile
from PySide6.QtGui import QUndoCommand
import imkit as imk


class SetImageCommand(QUndoCommand):
    def __init__(self, parent, file_path: str, img_array: np.ndarray, 
                 display: bool = True):
        super().__init__()
        self.main_window = parent
        self.update_image_history(file_path, img_array)
        self.first = True
        self.display_first_time = display

    def redo(self):
        if self.first:
            if not self.display_first_time:
                return
            
            file_path = self.main_window.image_files[self.main_window.curr_img_idx]
            
            # Ensure the file has proper history initialization
            if file_path not in self.main_window.current_history_index:
                self.main_window.current_history_index[file_path] = 0
            if file_path not in self.main_window.image_history:
                self.main_window.image_history[file_path] = [file_path]
                
            current_index = self.main_window.current_history_index[file_path]
            img_array = self.get_img(file_path, current_index)
            self.main_window.image_viewer.display_image_array(img_array)
            self.first = False

        if self.main_window.curr_img_idx >= 0:
            file_path = self.main_window.image_files[self.main_window.curr_img_idx]
            
            # Ensure proper initialization
            if file_path not in self.main_window.current_history_index:
                self.main_window.current_history_index[file_path] = 0
            if file_path not in self.main_window.image_history:
                self.main_window.image_history[file_path] = [file_path]
                
            current_index = self.main_window.current_history_index[file_path]
            
            if current_index < len(self.main_window.image_history[file_path]) - 1:
                current_index += 1
                self.main_window.current_history_index[file_path] = current_index

                img_array = self.get_img(file_path, current_index)

                self.main_window.image_data[file_path] = img_array
                self.main_window.image_viewer.display_image_array(img_array)

    def undo(self):
        if self.main_window.curr_img_idx >= 0:

            file_path = self.main_window.image_files[self.main_window.curr_img_idx]
            
            # Ensure proper initialization
            if file_path not in self.main_window.current_history_index:
                self.main_window.current_history_index[file_path] = 0
            if file_path not in self.main_window.image_history:
                self.main_window.image_history[file_path] = [file_path]
                
            current_index = self.main_window.current_history_index[file_path]
            
            if current_index > 0:
                current_index -= 1
                self.main_window.current_history_index[file_path] = current_index
                
                img_array = self.get_img(file_path, current_index)

                self.main_window.image_data[file_path] = img_array
                self.main_window.image_viewer.display_image_array(img_array)

   
    def update_image_history(self, file_path: str, img_array: np.ndarray):
        im = self.main_window.load_image(file_path)

        if not np.array_equal(im, img_array):
            self.main_window.image_data[file_path] = img_array
            
            # Update file path history
            history = self.main_window.image_history[file_path]
            current_index = self.main_window.current_history_index[file_path]
            
            # Remove any future history if we're not at the end
            del history[current_index + 1:]
            
            # # Save new image to temp file and add to history
            temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.png', dir=self.main_window.temp_dir)
            imk.write_image(temp_file.name, img_array)
            temp_file.close()

            history.append(temp_file.name)

            # Update in-memory history if this image is loaded
            if self.main_window.in_memory_history.get(file_path, []):
                in_mem_history = self.main_window.in_memory_history[file_path]
                del in_mem_history[current_index + 1:]
                in_mem_history.append(img_array.copy())

            self.main_window.current_history_index[file_path] = len(history) - 1

    def get_img(self, file_path, current_index):
        if self.main_window.in_memory_history.get(file_path, []):
            img_array = self.main_window.in_memory_history[file_path][current_index]
        else:
            img_array = imk.read_image(self.main_window.image_history[file_path][current_index])

        return img_array


class ToggleSkipImagesCommand(QUndoCommand):
    def __init__(self, main, file_paths: list[str], skip_status: bool):
        super().__init__()
        self.main = main
        self.file_paths = file_paths
        self.new_status = skip_status
        self.old_status = {
            path: main.image_states.get(path, {}).get('skip', False)
            for path in file_paths
        }

    def _apply_status(self, file_path: str, skip_status: bool):
        if file_path not in self.main.image_states:
            return
        self.main.image_states[file_path]['skip'] = skip_status

        try:
            idx = self.main.image_files.index(file_path)
        except ValueError:
            return

        item = self.main.page_list.item(idx)
        if item:
            fnt = item.font()
            fnt.setStrikeOut(skip_status)
            item.setFont(fnt)

    def redo(self):
        for file_path in self.file_paths:
            self._apply_status(file_path, self.new_status)

    def undo(self):
        for file_path in self.file_paths:
            self._apply_status(file_path, self.old_status.get(file_path, False))
